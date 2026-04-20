# 설치 및 설정 가이드

## 1. 의존성 설치

```bash
pip install -r requirements.txt
```

## 2. 환경변수 설정

`.env.example` 을 복사해 `.env` 로 만들고 필요한 값을 채웁니다.

```bash
cp .env.example .env
```

### 필수 값

- `OPENAI_API_KEY`: [OpenAI Platform](https://platform.openai.com/api-keys)에서 발급. 전사+후처리에 사용.

### 선택 값

- `WATCH_DIR`: 스마트폰 녹음을 자동 동기화하는 폴더 (예: `G:/내 드라이브/회의녹음`). 설정해두면 `watcher.py`나 `app.pyw`가 이 폴더를 감시.
- `PARTICIPANTS`: 참석자 이름을 콤마로 나열 ("김교수, 이조교"). GPT-4o 화자 매칭 힌트로 사용.
- `NOTION_API_KEY` + `NOTION_PARENT_PAGE_ID`: 회의록을 Notion에 자동 업로드.
- `OBSIDIAN_VAULT`: 옵시디언 볼트 루트 경로. 설정 시 `frontmatter + 태그`가 포함된 노트를 자동 저장.

## 3. 전사 테스트

단건:

```bash
python transcriber/transcribe.py /path/to/audio.m4a
```

결과물은 `transcriber/output/<파일명>_회의록_<timestamp>.md` 로 저장됩니다.

폴더 일괄 처리:

```bash
# WATCH_DIR이나 transcriber/input/ 아래의 모든 오디오를 순차 처리
python transcriber/transcribe.py
```

## 4. GUI 앱 사용 (Windows 권장)

```bash
# 창 없이 백그라운드 실행 (시스템 트레이 상주)
pythonw transcriber/app.pyw

# 개발용 — 콘솔 창 함께 열리게
python transcriber/app.pyw
```

- 폴더 감시를 켜면 `WATCH_DIR` 에 새 녹음파일이 떨어질 때마다 자동 감지 → 카테고리 선택 팝업 → 전사 → Notion/Obsidian 저장.
- 시스템 트레이 아이콘을 우클릭해 파일을 직접 선택할 수도 있습니다.

### Notion 카테고리 연동 (선택)

처음 `app.pyw` 실행 시 `transcriber/notion_folders.json` 파일이 자동 생성됩니다. 수동으로 각 카테고리의 `page_id`를 채워넣으세요:

```json
{
  "categories": {
    "전화": {
      "page_id": "YOUR_NOTION_PAGE_ID_HERE",
      "children": {}
    },
    "회의": {
      "page_id": "YOUR_NOTION_PAGE_ID_HERE",
      "children": {
        "학과회의": "SUB_PAGE_ID_HERE"
      }
    },
    "수업": { "page_id": "YOUR_NOTION_PAGE_ID_HERE", "children": {} }
  }
}
```

`page_id`는 Notion 페이지 URL의 마지막 32자 (하이픈 제거한 형태)입니다. 예: `https://notion.so/My-Page-abc123def456...` → `abc123def456...`.

## 트러블슈팅

- **ffmpeg not found**: `imageio-ffmpeg` 가 번들된 바이너리를 써서 별도 설치 불필요. 그래도 에러 나면 `pip install --upgrade imageio-ffmpeg`.
- **Notion 업로드 실패**: API Key가 해당 페이지에 접근 권한이 있는지 (Notion의 Integrations → Share with pages) 확인.
- **전사 결과가 비어있음**: 오디오 파일이 0바이트거나 손상된 경우. ffmpeg로 재인코딩 시도.
