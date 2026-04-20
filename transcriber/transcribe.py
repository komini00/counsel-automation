"""
회의/상담 녹음 자동화 스크립트
- OpenAI gpt-4o-mini-transcribe: 음성 → 텍스트 전사
- GPT-4o: 화자 구분(diarization 후처리) + 전사 교정 + 구조화된 메모 생성 (Notion 형식)
- 선택: Notion 업로드, Obsidian 볼트 저장

필수 환경변수 (.env):
    OPENAI_API_KEY

선택 환경변수:
    PARTICIPANTS            # 참석자 목록 (화자 매칭 힌트용)
    NOTION_API_KEY          # Notion 업로드
    NOTION_PARENT_PAGE_ID   # 업로드 대상 페이지
    OBSIDIAN_VAULT          # Obsidian 볼트 루트 (설정 시 자동 저장)
    OBSIDIAN_MEETINGS_SUBPATH  # 회의록 저장 하위 경로 (기본: 60. Collections/63. Meetings)
    OBSIDIAN_LECTURES_SUBPATH  # 강의노트 저장 하위 경로 (기본: 70. Outputs/73. Courses)
    OBSIDIAN_AUTHOR         # 노트 author frontmatter 값
"""

import os
import re
import sys
import subprocess
from pathlib import Path
from datetime import datetime
from dotenv import load_dotenv
from openai import OpenAI
import imageio_ffmpeg

# .env 로드
load_dotenv(Path(__file__).parent.parent / ".env")
load_dotenv(Path(__file__).parent / ".env")  # 서브폴더 .env 도 허용

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
PARTICIPANTS = os.getenv("PARTICIPANTS", "")
NOTION_API_KEY = os.getenv("NOTION_API_KEY", "")
NOTION_PARENT_PAGE_ID = os.getenv("NOTION_PARENT_PAGE_ID", "")

OUTPUT_DIR = Path(__file__).parent / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
TEMP_DIR = Path(__file__).parent / "_temp_audio"
TEMP_DIR.mkdir(exist_ok=True)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
CHUNK_SECONDS = 1200      # 20분 단위 (25MB API 제한 대응)
AUDIO_BITRATE = "32k"
SAMPLE_RATE = "16000"

SUPPORTED_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".webm", ".mp4", ".aac"}
MATERIAL_EXTENSIONS = {".pdf", ".docx", ".pptx", ".txt", ".md"}


# === 회의자료 텍스트 추출 ===

def extract_text_from_pdf(path: Path) -> str:
    import pdfplumber
    texts = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text()
            if text:
                texts.append(text)
    return "\n".join(texts)


def extract_text_from_docx(path: Path) -> str:
    import docx
    doc = docx.Document(path)
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def extract_text_from_pptx(path: Path) -> str:
    from pptx import Presentation
    prs = Presentation(path)
    texts = []
    for slide_num, slide in enumerate(prs.slides, 1):
        slide_texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    if para.text.strip():
                        slide_texts.append(para.text.strip())
        if slide_texts:
            texts.append(f"[슬라이드 {slide_num}]\n" + "\n".join(slide_texts))
    return "\n\n".join(texts)


def extract_text_from_file(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            return extract_text_from_pdf(path)
        elif suffix == ".docx":
            return extract_text_from_docx(path)
        elif suffix == ".pptx":
            return extract_text_from_pptx(path)
        elif suffix in {".txt", ".md"}:
            return path.read_text(encoding="utf-8")
    except Exception as e:
        print(f"  [주의] 자료 읽기 실패 ({path.name}): {e}")
    return ""


def load_materials(material_paths: list) -> str:
    if not material_paths:
        return ""
    all_texts = []
    for p in material_paths:
        print(f"  자료 로드: {p.name}")
        text = extract_text_from_file(p)
        if text:
            all_texts.append(f"### {p.name}\n{text}")
    return "\n\n---\n\n".join(all_texts)


# === OpenAI 전사 ===

def _get_audio_duration(audio_path: Path) -> float:
    """ffmpeg로 오디오/비디오 길이 조회 (초)."""
    result = subprocess.run(
        [FFMPEG, "-i", str(audio_path)],
        capture_output=True, text=True, encoding="utf-8", errors="ignore"
    )
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", result.stderr)
    if m:
        h, mm, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return h * 3600 + mm * 60 + s
    return 0


def _extract_audio_chunks(audio_path: Path, chunk_seconds: int = CHUNK_SECONDS):
    """오디오를 20분 단위 mp3 청크로 추출 (25MB API 제한 대응)."""
    duration = _get_audio_duration(audio_path)
    if duration == 0:
        raise RuntimeError(f"오디오 길이를 읽을 수 없음: {audio_path}")
    chunks = []
    name = audio_path.stem
    start = 0
    idx = 0
    while start < duration:
        out_path = TEMP_DIR / f"{name}_chunk{idx:02d}.mp3"
        end = min(start + chunk_seconds, duration)
        cmd = [
            FFMPEG, "-y",
            "-ss", str(start),
            "-i", str(audio_path),
            "-t", str(end - start),
            "-vn",
            "-ac", "1",
            "-ar", SAMPLE_RATE,
            "-b:a", AUDIO_BITRATE,
            "-loglevel", "error",
            str(out_path),
        ]
        subprocess.run(cmd, check=True)
        size_mb = out_path.stat().st_size / 1024 / 1024
        chunks.append((out_path, start, size_mb))
        start += chunk_seconds
        idx += 1
    return chunks, duration


def transcribe_with_openai(audio_path: str) -> str:
    """오디오 → 텍스트 전사 (gpt-4o-mini-transcribe, 화자 구분은 별도 단계)."""
    audio_path = Path(audio_path)
    print(f"[1/4] OpenAI 전사 시작: {audio_path.name}")
    chunks, duration = _extract_audio_chunks(audio_path)
    print(f"   영상 길이: {duration/60:.1f}분, 청크 {len(chunks)}개")
    client = OpenAI(api_key=OPENAI_API_KEY)
    all_texts = []
    for chunk_path, offset, size_mb in chunks:
        mm_start = int(offset // 60)
        print(f"   → [{mm_start:02d}분~] 청크 전사 중 ({size_mb:.1f}MB)")
        with open(chunk_path, "rb") as f:
            resp = client.audio.transcriptions.create(
                model=TRANSCRIBE_MODEL,
                file=f,
                language="ko",
                response_format="text",
            )
        text = resp if isinstance(resp, str) else getattr(resp, "text", "")
        all_texts.append(text.strip())
        chunk_path.unlink()
    if TEMP_DIR.exists() and not any(TEMP_DIR.iterdir()):
        try:
            TEMP_DIR.rmdir()
            TEMP_DIR.mkdir(exist_ok=True)
        except Exception:
            pass
    full_text = " ".join(all_texts).strip()
    print(f"[1/4] 전사 완료! ({len(full_text)}자)")
    return full_text


# === 화자 구분 (GPT-4o 후처리) ===

PROMPT_DIARIZE = (
    "당신은 회의 전사 분석 전문가입니다.\n"
    "아래 전사 내용을 읽고 문맥을 분석하여 화자가 바뀌는 지점을 구분하세요.\n\n"
    "구분 규칙:\n"
    "1. 화자가 바뀌는 지점마다 줄바꿈 후 [화자 A], [화자 B] 등으로 태그를 붙이세요.\n"
    "2. 참석자 목록이 제공되면, 내용 단서(호명·역할·말투·주제)로 실제 이름 매칭을 시도하세요.\n"
    "   - 매칭되면 [화자 A - 이름] 형식.\n"
    "   - 불확실하면 [화자 A]만 붙이고, 이름은 생략하세요(오판 금지).\n"
    "3. 전사 원문 내용은 절대 수정·추가·삭제하지 마세요. 오로지 줄바꿈과 화자 태그만 삽입.\n"
    "4. 회의자료가 있으면 고유명사·용어 이해에만 참고(화자 추정의 보조 단서).\n"
    "5. 화자가 1명뿐인 것이 분명하면 [화자 A] 하나만 사용.\n"
)


def diarize_with_gpt(transcript: str, material_text: str = "", participants: str = "") -> str:
    """전사 텍스트에 화자 구분을 후처리로 추가 (GPT-4o 사용)."""
    print("[2/4] 화자 구분 후처리 중...")
    client = OpenAI(api_key=OPENAI_API_KEY)
    MAX_CHARS = 40000
    if len(transcript) <= MAX_CHARS:
        return _diarize_chunk(transcript, material_text, participants, client)
    segments = []
    pos = 0
    while pos < len(transcript):
        end = min(pos + MAX_CHARS, len(transcript))
        if end < len(transcript):
            for delim in (". ", "! ", "? ", ".\n", "? ", "! "):
                idx = transcript.rfind(delim, pos, end)
                if idx > pos:
                    end = idx + len(delim)
                    break
        segments.append(transcript[pos:end])
        pos = end
    print(f"   긴 전사 감지 → {len(segments)}개 청크로 분할 처리")
    results = []
    for i, seg in enumerate(segments, 1):
        print(f"   → 청크 {i}/{len(segments)} 처리 중")
        results.append(_diarize_chunk(seg, material_text, participants, client))
    print("[2/4] 화자 구분 완료!")
    return "\n".join(results)


def _diarize_chunk(transcript: str, material_text: str, participants: str, client: OpenAI) -> str:
    user_parts = []
    if participants.strip():
        user_parts.append(f"=== 참석자 목록 ===\n{participants}")
    if material_text.strip():
        user_parts.append(f"=== 회의자료(참고) ===\n{material_text[:3000]}")
    user_parts.append(f"=== 전사 내용 ===\n{transcript}")
    resp = client.chat.completions.create(
        model="gpt-4o",
        temperature=0.1,
        messages=[
            {"role": "system", "content": PROMPT_DIARIZE},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ],
    )
    return resp.choices[0].message.content.strip()


# === GPT 처리 (2-pass) ===

def _extract_date_from_filename(filename: str) -> str:
    match = re.search(r'(\d{4})(\d{2})(\d{2})', filename)
    if match:
        return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
    match = re.search(r'(\d{2})(\d{2})(\d{2})', filename)
    if match:
        return f"20{match.group(1)}-{match.group(2)}-{match.group(3)}"
    return datetime.now().strftime('%Y-%m-%d')


PROMPT_CORRECT = (
    "당신은 음성 전사 교정 전문가입니다.\n"
    "아래 음성 전사 내용에서 오류를 교정하세요.\n\n"
    "교정 규칙:\n"
    "1. 회의자료에 나오는 용어·고유명사·숫자를 기준으로 전사 오류를 수정하세요.\n"
    "2. 문맥상 명확한 오타, 음절 누락, 잘못 인식된 단어를 교정하세요.\n"
    "3. 화자 구분([화자 N])과 발화 순서는 절대 변경하지 마세요.\n"
    "4. 내용을 추가하거나 삭제하지 마세요. 오류 교정만 수행하세요.\n"
    "5. 교정된 전사 내용만 출력하세요. 설명이나 주석은 붙이지 마세요.\n"
)

PROMPT_CORRECT_NO_MATERIAL = (
    "당신은 음성 전사 교정 전문가입니다.\n"
    "아래 음성 전사 내용에서 오류를 교정하세요.\n\n"
    "교정 규칙:\n"
    "1. 문맥상 명확한 오타, 음절 누락, 잘못 인식된 단어를 교정하세요.\n"
    "2. 화자 구분([화자 N])과 발화 순서는 절대 변경하지 마세요.\n"
    "3. 내용을 추가하거나 삭제하지 마세요. 오류 교정만 수행하세요.\n"
    "4. 교정된 전사 내용만 출력하세요. 설명이나 주석은 붙이지 마세요.\n"
)


def correct_transcript(transcript: str, material_text: str) -> str:
    """Pass 1: 전사 내용을 GPT로 교정"""
    has_material = bool(material_text.strip())
    label = "있음" if has_material else "없음"
    print(f"[2/4] 전사 교정 중... (회의자료 {label})")
    client = OpenAI(api_key=OPENAI_API_KEY)
    system_prompt = PROMPT_CORRECT if has_material else PROMPT_CORRECT_NO_MATERIAL
    user_content = ""
    if has_material:
        user_content += f"=== 회의자료 ===\n{material_text}\n\n"
    user_content += f"=== 전사 내용 ===\n{transcript}"
    response = client.chat.completions.create(
        model="gpt-4o",
        temperature=0.2,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    )
    corrected = response.choices[0].message.content
    print("[2/4] 전사 교정 완료!")
    return corrected


# === 시간순 주요 발언 선별 기준 ===

_KEY_QUOTES_CRITERIA = (
    "선별 기준 (해당하는 발언만 추출):\n"
    "- 방향 전환: 새로운 주제/안건으로 넘어가는 발언\n"
    "- 결정/합의: ~하기로 했다, ~로 가자\n"
    "- 지시/요청: ~해주세요, ~까지 해오세요\n"
    "- 근거 제시: 왜 그렇게 해야 하는지 이유를 설명하는 발언\n"
    "- 반론/이의: 기존 방향에 반대하거나 다른 의견\n"
    "- 약속/일정: 날짜, 금액, 조건 등 구체적 수치 포함\n"
    "- 책임 배분: 누가 뭘 한다는 역할 분담\n"
    "- 핵심 설명: 개념/사례/경험담 등 내용의 뼈대\n"
    "- 질의응답: 질문과 그에 대한 답변\n"
    "- 미결/보류: 결론 없이 넘어간 것, 다음에 다시 논의하기로 한 것\n\n"
    "제외: 인사/잡담/반복, 단순 동의(네, 맞아요), 행정적 안내(출석, 자리 배치)\n\n"
    "★ 필수 분량 규칙 (반드시 지키세요):\n"
    "- 전사 내용 500자 이하: 2~3단계\n"
    "- 전사 내용 500자 초과: 반드시 최소 10단계 이상, 최대 15단계까지 추출하세요.\n"
    "- 5단계 이하로 작성하면 안 됩니다. 10개 미만이면 기준을 더 넓게 적용해서 추가하세요.\n"
    "이 섹션만 읽어도 '무슨 이야기를 했는지' 전체 흐름이 파악되어야 합니다.\n\n"
)


PROMPT_SHORT = (
    "당신은 전문 비서입니다.\n"
    "짧은 통화/대화 전사 내용을 Notion 마크다운 형식의 통화 메모로 정리하세요.\n"
    "오타나 어색한 전사 결과는 문맥에 맞게 보정하세요.\n\n"
    "중요 규칙:\n"
    "- 전사 내용에 명시적으로 언급된 사실만 작성하세요.\n"
    "- 기한은 전사에서 언급된 것만, 미언급 시 '미정'.\n\n"
    "Notion 색상 규칙:\n"
    "- 결정/약속 사항: 파란색 {color=\"blue\"}\n"
    "- 기한이 있는 항목: <span color=\"red\">텍스트</span>\n\n"
    "아래 형식으로 출력:\n\n"
    '::: callout {icon="📞" color="blue_bg"}\n'
    "**통화 메모** — (파일명)\n"
    ":::\n\n"
    "## 기본 정보\n"
    "- **파일명:** (원본 파일명)\n"
    "- **일시:** (날짜 + 시간)\n"
    "- **통화 상대:** (이름/소속)\n\n"
    "## 용건\n"
    "(1~3줄로 핵심 내용)\n\n"
    "## 결정/약속 사항 {color=\"blue\"}\n"
    "(확정된 것만 간단히 나열, 각 항목 <span color=\"blue\">파란색</span>)\n\n"
    "## 시간순 주요 발언\n"
    "대화 흐름에 따라 핵심 발언을 시간순으로 추출하세요.\n"
    "각 단계마다 맥락(왜 이 이야기가 나왔는지)을 한 줄로 쓰고, 원문에 가까운 발언을 인용하세요.\n\n"
    + _KEY_QUOTES_CRITERIA +
    "### 1단계: (주제/맥락)\n"
    "> \"핵심 발언 원문\" — 화자명\n\n"
    "### 2단계: (주제/맥락)\n"
    "> \"핵심 발언 원문\" — 화자명\n\n"
    "(흐름에 따라 단계 수는 자유롭게 조절)\n\n"
    "## 메모\n"
    "(추가 참고 사항)"
)

PROMPT_LONG = (
    "당신은 전문 회의록 작성자입니다.\n"
    "음성 전사 내용을 Notion 마크다운 형식의 구조화된 회의록으로 정리하세요.\n\n"
    "중요 규칙:\n"
    "1. '최종적으로 뭘 하기로 했는가'를 명확히 정리하는 것이 핵심입니다.\n"
    "2. 전사 내용에 명시적으로 언급된 사실만 작성하세요.\n"
    "3. 액션아이템의 기한은 전사에서 언급된 것만, 미언급 시 '미정'.\n"
    "4. 결정사항은 실제로 합의된 것만. 논의만 된 것은 '논의 내용'에.\n\n"
    "Notion 색상·서식 규칙 (반드시 적용):\n"
    "- 최종 결정사항 헤딩: {color=\"blue\"}, 각 항목을 <span color=\"blue\">파란색</span>\n"
    "- 액션 아이템 헤딩: {color=\"red\"}, 테이블의 기한 열 배경: red_bg\n"
    "- 회의 요약: callout 블록 (아이콘 💡, 배경 green_bg)\n"
    "- 미결 사항: callout 블록 (아이콘 ⚠️, 배경 orange_bg)\n"
    "- 중요 키워드나 고유명사: <span color=\"purple\">보라색</span>\n"
    "- 액션 아이템 테이블: Notion HTML 테이블 형식 사용\n\n"
    "아래 형식으로 출력:\n\n"
    '::: callout {icon="📋" color="blue_bg"}\n'
    "**회의록** — (파일명)\n"
    ":::\n\n"
    "## 기본 정보\n"
    "- **파일명:** (원본 파일명)\n"
    "- **회의일시:** (날짜)\n"
    "- **참석자:** (화자 매칭)\n\n"
    "## 최종 결정사항 {color=\"blue\"}\n"
    "1. <span color=\"blue\">결정사항1</span>\n"
    "2. <span color=\"blue\">결정사항2</span>\n\n"
    "## 액션 아이템 {color=\"red\"}\n"
    '<table header-row="true" fit-page-width="true">\n'
    "\t<colgroup>\n"
    '\t\t<col color="gray_bg">\n'
    "\t\t<col>\n"
    '\t\t<col color="red_bg">\n'
    "\t</colgroup>\n"
    "\t<tr>\n"
    "\t\t<td>**담당자**</td>\n"
    "\t\t<td>**할 일**</td>\n"
    "\t\t<td>**기한**</td>\n"
    "\t</tr>\n"
    "\t<tr>\n"
    "\t\t<td>이름</td>\n"
    "\t\t<td>내용</td>\n"
    "\t\t<td>날짜</td>\n"
    "\t</tr>\n"
    "</table>\n\n"
    "## 회의 요약 {color=\"green\"}\n"
    '::: callout {icon="💡" color="green_bg"}\n'
    "요약 내용\n"
    ":::\n\n"
    "## 주요 안건별 논의 내용\n"
    "### 1. 안건명\n"
    "- 논의 내용\n\n"
    "## 시간순 주요 발언\n"
    "회의 흐름에 따라 핵심 발언을 시간순으로 추출하세요.\n"
    "각 단계마다 맥락(왜 이 이야기가 나왔는지)을 한 줄로 쓰고, 원문에 가까운 발언을 인용하세요.\n\n"
    + _KEY_QUOTES_CRITERIA +
    "### 1단계: (주제/맥락)\n"
    "> \"핵심 발언 원문\" — 화자명\n\n"
    "### 2단계: (주제/맥락)\n"
    "> \"핵심 발언 원문\" — 화자명\n\n"
    "(흐름에 따라 단계 수는 자유롭게 조절)\n\n"
    "## 미결 사항 {color=\"orange\"}\n"
    '::: callout {icon="⚠️" color="orange_bg"}\n'
    "- 미결 항목\n"
    ":::"
)


PROMPT_LECTURE = (
    "당신은 대학 강의 노트 정리 전문가입니다.\n"
    "교수자의 강의 전사 내용을 Notion 마크다운 형식의 상세한 강의 노트로 정리하세요.\n"
    "화자는 1명(교수자)이므로 화자 구분은 불필요합니다.\n\n"
    "중요 규칙:\n"
    "1. 강의에서 반드시 **10개 이상의 핵심 키워드**를 추출하세요.\n"
    "2. 핵심 키워드를 강의 순서대로 배치하고, 각 키워드별로 교수자가 설명한 내용을 정리하세요.\n"
    "3. 각 키워드 설명에는 반드시 교수자의 **직접 발언을 인용** (> 블록)하세요. 전사 원문에 가까운 표현을 사용하세요.\n"
    "4. 전사 내용에 명시적으로 언급된 사실만 작성하세요.\n"
    "5. 오타나 어색한 전사 결과는 문맥에 맞게 보정하세요.\n"
    "6. 다른 수업에서 참고할 수 있도록 충분히 상세하게 작성하세요.\n"
    "7. 마지막에 반드시 **시험 예상 문제**를 출제하세요 (주관식 2문제 + 객관식 5문제).\n\n"
    "출력 형식은 강의 요약 callout, 핵심 키워드 목록, 키워드별 상세 설명, 시간순 주요 발언, 시험 예상 문제(객관식 5 + 주관식 2) 순으로 작성하세요."
)


def generate_meeting_minutes(transcript: str, filename: str, material_text: str = "", category: str = "") -> str:
    """Pass 2: 교정된 전사 내용을 회의록으로 변환"""
    print("[3/4] GPT-4o 회의록 생성 중...")
    client = OpenAI(api_key=OPENAI_API_KEY)
    if category == "수업":
        system_prompt = PROMPT_LECTURE
    elif len(transcript) < 500:
        system_prompt = PROMPT_SHORT
    else:
        system_prompt = PROMPT_LONG
    file_date = _extract_date_from_filename(filename)
    participants_line = ""
    if PARTICIPANTS:
        participants_line = "\n참석 가능한 사람 목록 (화자 매칭 참고): " + PARTICIPANTS
    user_prompt = (
        f"파일명: {filename}\n"
        f"녹음일자: {file_date}\n"
        f"작성일: {datetime.now().strftime('%Y-%m-%d')}"
        f"{participants_line}\n\n"
    )
    if material_text.strip():
        user_prompt += f"=== 회의자료 (참고용) ===\n{material_text}\n\n"
    user_prompt += f"=== 전사 내용 ===\n{transcript}"
    response = client.chat.completions.create(
        model="gpt-4o",
        temperature=0.3,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    )
    minutes = response.choices[0].message.content
    print("[3/4] 회의록 생성 완료!")
    return minutes


# === 저장 ===

def save_meeting_minutes(minutes: str, raw_transcript: str, corrected_transcript: str, original_filename: str):
    stem = Path(original_filename).stem
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = OUTPUT_DIR / f"{stem}_회의록_{timestamp}.md"
    content = minutes + "\n"
    if corrected_transcript != raw_transcript:
        content += (
            "\n\n---\n\n## 교정된 전사 내용\n"
            "<details>\n<summary>펼쳐보기</summary>\n\n"
            f"{corrected_transcript}\n\n</details>\n"
        )
    content += (
        "\n\n---\n\n## 원본 전사 내용\n"
        "<details>\n<summary>펼쳐보기</summary>\n\n"
        f"{raw_transcript}\n\n</details>\n"
    )
    output_file.write_text(content, encoding="utf-8")
    print(f"[4/4] 저장 완료: {output_file}")
    return output_file


# === 옵시디언 저장 (선택) ===

OBSIDIAN_VAULT = os.getenv("OBSIDIAN_VAULT", "")
OBSIDIAN_MEETINGS_SUBPATH = os.getenv("OBSIDIAN_MEETINGS_SUBPATH", "60. Collections/63. Meetings")
OBSIDIAN_LECTURES_SUBPATH = os.getenv("OBSIDIAN_LECTURES_SUBPATH", "70. Outputs/73. Courses")
OBSIDIAN_AUTHOR = os.getenv("OBSIDIAN_AUTHOR", "")


def _strip_notion_formatting(md: str) -> str:
    """Notion 전용 마크다운 서식을 옵시디언용으로 변환"""
    md = re.sub(
        r'::: callout \{icon="(.+?)" color="(.+?)"\}\n(.+?)\n:::',
        r'> [!\1] \3',
        md, flags=re.DOTALL,
    )
    md = re.sub(r'<span color="\w+">(.+?)</span>', r'**\1**', md)
    md = re.sub(r'\s*\{color="\w+"\}', '', md)
    return md


def _build_note_title(category: str, sub_name: str, file_date: str) -> str:
    if category == "수업":
        return f"수업 - {sub_name} - 강의노트 ({file_date})" if sub_name else f"수업 - 강의노트 ({file_date})"
    elif category == "전화":
        return f"전화 - {sub_name} - 회의록 ({file_date})" if sub_name else f"전화 - 회의록 ({file_date})"
    else:
        return f"회의 - {sub_name} - 회의록 ({file_date})" if sub_name else f"회의 - 회의록 ({file_date})"


def save_to_obsidian(minutes: str, raw_transcript: str, corrected_transcript: str,
                     original_filename: str, category: str = "", sub_name: str = ""):
    """회의록을 옵시디언 볼트에 마크다운 파일로 저장 (OBSIDIAN_VAULT 환경변수 필요)"""
    if not OBSIDIAN_VAULT:
        return

    vault = Path(OBSIDIAN_VAULT)
    if not vault.exists():
        print(f"[Obsidian] 볼트 경로 없음: {vault}")
        return

    file_date = _extract_date_from_filename(original_filename)

    if category == "수업":
        dest_dir = vault / OBSIDIAN_LECTURES_SUBPATH
        note_type, tags = "curriculum", ["lecture", "transcription"]
    else:
        dest_dir = vault / OBSIDIAN_MEETINGS_SUBPATH
        note_type = "meeting"
        tags = ["meeting", "phone"] if category == "전화" else ["meeting", "transcription"]

    dest_dir.mkdir(parents=True, exist_ok=True)
    note_title = _build_note_title(category, sub_name, file_date)
    obsidian_minutes = _strip_notion_formatting(minutes)

    main_content = obsidian_minutes.split("\n---\n\n## 교정된 전사 내용")[0]
    main_content = main_content.split("\n---\n\n## 원본 전사 내용")[0]
    tags_yaml = "\n".join(f"  - {t}" for t in tags)

    transcript_section = ""
    if corrected_transcript and corrected_transcript != raw_transcript:
        transcript_section += f"\n\n---\n\n## 교정된 전사 내용\n\n{corrected_transcript}\n"
    if raw_transcript:
        transcript_section += f"\n\n---\n\n## 원본 전사 내용\n\n{raw_transcript}\n"

    author_line = f'author:\n  - "[[{OBSIDIAN_AUTHOR}]]"\n' if OBSIDIAN_AUTHOR else ""

    content = (
        f"---\n"
        f"type: {note_type}\n"
        f"aliases:\n"
        f"  - {note_title}\n"
        f"{author_line}"
        f"date created: {file_date}\n"
        f"date modified: {file_date}\n"
        f"status: completed\n"
        f"tags:\n"
        f"{tags_yaml}\n"
        f"---\n\n"
        f"# {note_title}\n\n"
        f"{main_content.strip()}\n"
        f"{transcript_section}"
    )

    safe_title = re.sub(r'[<>:"/\\|?*]', '_', note_title)
    output_path = dest_dir / f"{safe_title}.md"
    output_path.write_text(content, encoding="utf-8")
    print(f"[Obsidian] 저장 완료: {output_path.name}")


# === 처리 로직 ===

def process_audio(audio_path: str, material_paths: list = None, category: str = "", sub_name: str = ""):
    audio_path = Path(audio_path)
    material_paths = material_paths or []
    if not audio_path.exists():
        print(f"파일을 찾을 수 없습니다: {audio_path}")
        sys.exit(1)
    if audio_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        print(f"지원하지 않는 형식: {audio_path.suffix}")
        sys.exit(1)

    material_text = load_materials(material_paths)
    raw_transcript = transcribe_with_openai(str(audio_path))
    if not raw_transcript:
        print("전사 결과가 비어있습니다.")
        sys.exit(1)

    if category != "수업":
        diarized_transcript = diarize_with_gpt(raw_transcript, material_text, PARTICIPANTS)
    else:
        diarized_transcript = raw_transcript

    corrected_transcript = correct_transcript(diarized_transcript, material_text)
    minutes = generate_meeting_minutes(corrected_transcript, audio_path.name, material_text, category)
    output_file = save_meeting_minutes(minutes, raw_transcript, corrected_transcript, audio_path.name)

    if NOTION_API_KEY:
        try:
            from notion_upload import upload_to_notion
            file_date = _extract_date_from_filename(audio_path.name)
            title = _build_note_title(category, sub_name, file_date)
            upload_to_notion(title, minutes, NOTION_API_KEY, NOTION_PARENT_PAGE_ID or None)
        except Exception as e:
            print(f"[Notion] 업로드 오류: {e}")

    try:
        save_to_obsidian(minutes, raw_transcript, corrected_transcript, audio_path.name, category, sub_name)
    except Exception as e:
        print(f"[Obsidian] 저장 오류: {e}")

    print(f"\n{'='*50}\n완료! 회의록: {output_file}\n{'='*50}")
    return output_file


def collect_inputs(input_dir: Path) -> list:
    items = []
    for entry in sorted(input_dir.iterdir()):
        if entry.is_file() and entry.suffix.lower() in SUPPORTED_EXTENSIONS:
            items.append({"audio": entry, "materials": [], "label": entry.name})
        elif entry.is_dir():
            audio_files = [f for f in entry.iterdir()
                           if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS]
            material_files = [f for f in entry.iterdir()
                              if f.is_file() and f.suffix.lower() in MATERIAL_EXTENSIONS]
            for af in audio_files:
                items.append({"audio": af, "materials": material_files,
                              "label": f"{entry.name}/{af.name}"})
    return items


def process_all_in_input():
    watch_env = os.getenv("WATCH_DIR", "")
    input_dir = Path(watch_env) if watch_env else Path(__file__).parent / "input"
    input_dir.mkdir(exist_ok=True)
    items = collect_inputs(input_dir)
    if not items:
        print(f"처리할 오디오 파일이 없습니다: {input_dir}")
        return
    print(f"처리할 항목: {len(items)}개\n")
    for item in items:
        try:
            mat_info = f" + 자료 {len(item['materials'])}개" if item["materials"] else ""
            print(f">>> {item['label']}{mat_info}")
            process_audio(str(item["audio"]), item["materials"])
            print()
        except Exception as e:
            print(f"오류 발생 ({item['label']}): {e}\n")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        audio = Path(sys.argv[1])
        materials = [f for f in audio.parent.iterdir()
                     if f.is_file() and f.suffix.lower() in MATERIAL_EXTENSIONS]
        process_audio(sys.argv[1], materials)
    else:
        process_all_in_input()
