# Meeting Transcriber

회의·수업·통화 녹음을 **OpenAI 전사 + GPT-4o 구조화**로 자동 변환하고, 필요 시 **Notion / Obsidian에 자동 저장**하는 Python 툴킷입니다.

## 무엇을 해결하나

일상적으로 쌓이는 10분~2시간 녹음 파일을 "다시 듣지 않고도 핵심을 파악할 수 있는 문서"로 바꾸는 3단계 파이프라인을 제공합니다.

1. **녹음 → 전사**: OpenAI `gpt-4o-mini-transcribe` (CLOVA Speech 대비 약 60% 저렴) + 20분 단위 청킹으로 25MB API 제한 회피.
2. **GPT-4o 2-pass 후처리**: 화자 구분(diarization) → 용어·고유명사 교정 → 구조화된 회의록/통화 메모/강의 노트 생성.
3. **자동 저장**: 로컬 MD + Notion 카테고리별 업로드 + Obsidian 볼트 동기화 (모두 선택).

카테고리(전화·회의·수업)에 따라 출력 형식이 달라집니다.
- **전화**: 통화 메모(용건, 결정/약속, 시간순 핵심 발언)
- **회의**: 회의록(최종 결정사항, 액션 아이템 테이블, 미결 사항, 시간순 주요 발언)
- **수업**: 강의 노트(핵심 키워드 10개 이상, 키워드별 상세 + 교수자 직접 인용, 객관식 5 + 주관식 2 시험 예상 문제)

## 아키텍처

```
┌─────────────────┐   ┌─────────────────┐   ┌──────────────────┐
│ 스마트폰 녹음   │ → │ Google Drive   │ → │ watcher.py       │
│ (m4a)          │   │ 동기화 폴더    │   │ (폴더 감시)      │
└─────────────────┘   └─────────────────┘   └──────────────────┘
                                                     │
                                                     ▼
┌──────────────────────────────────────────────────────────┐
│ transcribe.py                                            │
│  ① gpt-4o-mini-transcribe → 전사 (20분 청크, 25MB 제한) │
│  ② GPT-4o → 화자 구분 (diarization post-processing)     │
│  ③ GPT-4o → 오타·용어 교정 (Pass 1)                     │
│  ④ GPT-4o → 구조화된 회의록 생성 (Pass 2)               │
└──────────────────────────────────────────────────────────┘
                              │
             ┌────────────────┼──────────────┐
             ▼                ▼              ▼
     ┌─────────────┐  ┌─────────────┐  ┌──────────────────┐
     │ 로컬 MD     │  │ Notion 업로드│  │ Obsidian 볼트    │
     │ (output/)   │  │ (카테고리별) │  │ (선택)           │
     └─────────────┘  └─────────────┘  └──────────────────┘
```

## 주요 기능

- **데스크톱 GUI** (`app.pyw`): Tkinter + 시스템 트레이 상주. Google Drive 폴더를 자동 감시하다가 새 녹음 감지 시 카테고리 선택 팝업 → 전사 → 업로드.
- **카테고리별 Notion 폴더**: `notion_folders.json` 로 전화/회의/수업별로 업로드 위치를 지정. 하위 폴더는 GUI에서 추가 시 자동으로 Notion 페이지 생성.
- **Obsidian 자동 저장**: YAML frontmatter + 태그 + Notion→Obsidian 서식 변환 (`::: callout` → `> [!icon]`).
- **회의자료 맥락 주입**: 같은 폴더의 PDF/DOCX/PPTX 자료를 자동으로 읽어 용어·고유명사 교정에 활용.
- **긴 전사 안전 처리**: 40000자 초과 시 문장 경계에서 청크 분할 → GPT-4o 컨텍스트 한계 대응.

## 빠른 시작

```bash
# 1. 클론 & 의존성
git clone https://github.com/komini00/meeting-transcriber.git
cd meeting-transcriber
pip install -r requirements.txt

# 2. 환경변수 설정
cp .env.example .env
# .env 편집: OPENAI_API_KEY 등 입력

# 3. 전사 단건 실행
python transcriber/transcribe.py "/path/to/audio.m4a"

# 4. 폴더 감시 모드 (GUI, Windows 권장)
pythonw transcriber/app.pyw
```

자세한 설정은 [docs/SETUP.md](docs/SETUP.md) 참고.

## 지원 포맷

- **오디오/비디오**: `.mp3`, `.m4a`, `.wav`, `.ogg`, `.flac`, `.webm`, `.mp4`, `.aac`
- **회의자료 (선택, 맥락 주입용)**: `.pdf`, `.docx`, `.pptx`, `.txt`, `.md`

## 라이선스

MIT License — 자유롭게 가져다 쓰세요. 개선 PR 환영.

## Credits

- OpenAI (`gpt-4o-mini-transcribe`, `gpt-4o`)
- watchdog, pystray, winotify, Pillow, imageio-ffmpeg
- pdfplumber, python-docx, python-pptx
- Notion API
