"""
Notion API를 통한 회의록 업로드
- 회의록 마크다운 → Notion 블록 변환
- Notion 페이지 생성
"""

import re
import requests


NOTION_API_URL = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"

# 색상 매핑: 마크다운 → Notion API
COLOR_MAP = {
    "blue": "blue", "red": "red", "green": "green",
    "orange": "orange", "purple": "purple", "gray": "gray",
    "blue_bg": "blue_background", "red_bg": "red_background",
    "green_bg": "green_background", "orange_bg": "orange_background",
    "gray_bg": "gray_background",
}


def _map_color(color: str) -> str:
    return COLOR_MAP.get(color, color.replace("_bg", "_background"))


def _parse_rich_text(text: str) -> list:
    """인라인 마크다운을 Notion rich_text 배열로 변환"""
    result = []
    # 패턴: **bold**, <span color="X">text</span>, 일반 텍스트
    pattern = r'(\*\*(.+?)\*\*|<span color="(\w+)">(.+?)</span>)'
    pos = 0
    for m in re.finditer(pattern, text):
        # 매치 전 일반 텍스트
        if m.start() > pos:
            plain = text[pos:m.start()]
            if plain:
                result.append({"type": "text", "text": {"content": plain}})
        if m.group(2):  # **bold**
            result.append({
                "type": "text",
                "text": {"content": m.group(2)},
                "annotations": {"bold": True},
            })
        elif m.group(4):  # <span color="X">text</span>
            result.append({
                "type": "text",
                "text": {"content": m.group(4)},
                "annotations": {"color": _map_color(m.group(3))},
            })
        pos = m.end()
    # 나머지 텍스트
    if pos < len(text):
        remaining = text[pos:]
        if remaining:
            result.append({"type": "text", "text": {"content": remaining}})
    if not result:
        result.append({"type": "text", "text": {"content": text}})
    return result


def _heading_block(level: int, text: str, color: str = "default") -> dict:
    key = f"heading_{level}"
    return {
        "type": key,
        key: {"rich_text": _parse_rich_text(text), "color": color},
    }


def _paragraph_block(text: str) -> dict:
    return {
        "type": "paragraph",
        "paragraph": {"rich_text": _parse_rich_text(text)},
    }


def _bulleted_block(text: str) -> dict:
    return {
        "type": "bulleted_list_item",
        "bulleted_list_item": {"rich_text": _parse_rich_text(text)},
    }


def _numbered_block(text: str) -> dict:
    return {
        "type": "numbered_list_item",
        "numbered_list_item": {"rich_text": _parse_rich_text(text)},
    }


def _callout_block(text: str, icon: str = "📋", color: str = "blue_background") -> dict:
    return {
        "type": "callout",
        "callout": {
            "rich_text": _parse_rich_text(text),
            "icon": {"type": "emoji", "emoji": icon},
            "color": color,
        },
    }


def _divider_block() -> dict:
    return {"type": "divider", "divider": {}}


def _table_block(rows: list) -> list:
    """HTML 테이블을 Notion 테이블 블록으로 변환"""
    if not rows:
        return []
    width = max(len(r) for r in rows)
    table = {
        "type": "table",
        "table": {
            "table_width": width,
            "has_column_header": True,
            "has_row_header": False,
            "children": [],
        },
    }
    for row in rows:
        cells = []
        for cell in row:
            cells.append(_parse_rich_text(cell))
        # 부족한 셀 채우기
        while len(cells) < width:
            cells.append([{"type": "text", "text": {"content": ""}}])
        table["table"]["children"].append({
            "type": "table_row",
            "table_row": {"cells": cells},
        })
    return [table]


def _parse_html_table(html: str) -> list:
    """간단한 HTML 테이블 파싱 → 2D 배열"""
    rows = []
    for tr_match in re.finditer(r'<tr>(.*?)</tr>', html, re.DOTALL):
        cells = re.findall(r'<td>(.*?)</td>', tr_match.group(1), re.DOTALL)
        cells = [re.sub(r'<[^>]+>', '', c).strip() for c in cells]
        if cells:
            rows.append(cells)
    return rows


def markdown_to_blocks(md: str) -> list:
    """회의록 마크다운을 Notion API 블록 배열로 변환"""
    blocks = []
    lines = md.split("\n")
    i = 0

    while i < len(lines):
        line = lines[i]

        # --- 구분선
        if line.strip() == "---":
            blocks.append(_divider_block())
            i += 1
            continue

        # ::: callout 블록
        if line.strip().startswith("::: callout"):
            icon_m = re.search(r'icon="(.+?)"', line)
            color_m = re.search(r'color="(.+?)"', line)
            icon = icon_m.group(1) if icon_m else "💡"
            color = _map_color(color_m.group(1)) if color_m else "blue_background"
            # callout 내용 수집
            callout_lines = []
            i += 1
            while i < len(lines) and lines[i].strip() != ":::":
                callout_lines.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1  # skip closing :::
            blocks.append(_callout_block("\n".join(callout_lines).strip(), icon, color))
            continue

        # <table> 블록
        if line.strip().startswith("<table"):
            table_html = []
            while i < len(lines):
                table_html.append(lines[i])
                if "</table>" in lines[i]:
                    i += 1
                    break
                i += 1
            rows = _parse_html_table("\n".join(table_html))
            blocks.extend(_table_block(rows))
            continue

        # <details> 블록 (전사 내용 - 토글)
        if line.strip() == "<details>":
            i += 1
            # <summary> 찾기
            summary = "펼쳐보기"
            if i < len(lines) and "<summary>" in lines[i]:
                sm = re.search(r'<summary>(.*?)</summary>', lines[i])
                if sm:
                    summary = sm.group(1)
                i += 1
            # 내용 수집
            detail_lines = []
            while i < len(lines) and lines[i].strip() != "</details>":
                detail_lines.append(lines[i])
                i += 1
            if i < len(lines):
                i += 1  # skip </details>
            # 토글 블록으로 변환
            toggle = {
                "type": "toggle",
                "toggle": {
                    "rich_text": _parse_rich_text(summary),
                    "children": [_paragraph_block("\n".join(detail_lines).strip())],
                },
            }
            blocks.append(toggle)
            continue

        # ## 헤딩 (색상 포함)
        h2_match = re.match(r'^## (.+?)(?:\s*\{color="(\w+)"\})?\s*$', line)
        if h2_match:
            color = _map_color(h2_match.group(2)) if h2_match.group(2) else "default"
            blocks.append(_heading_block(2, h2_match.group(1).strip(), color))
            i += 1
            continue

        # ### 헤딩
        h3_match = re.match(r'^### (.+?)(?:\s*\{color="(\w+)"\})?\s*$', line)
        if h3_match:
            color = _map_color(h3_match.group(2)) if h3_match.group(2) else "default"
            blocks.append(_heading_block(3, h3_match.group(1).strip(), color))
            i += 1
            continue

        # - 불렛 리스트
        bullet_match = re.match(r'^- (.+)$', line)
        if bullet_match:
            blocks.append(_bulleted_block(bullet_match.group(1)))
            i += 1
            continue

        # 1. 번호 리스트
        num_match = re.match(r'^\d+\.\s+(.+)$', line)
        if num_match:
            blocks.append(_numbered_block(num_match.group(1)))
            i += 1
            continue

        # 빈 줄 스킵
        if not line.strip():
            i += 1
            continue

        # 일반 텍스트 → 문단
        blocks.append(_paragraph_block(line))
        i += 1

    return blocks


def upload_to_notion(title: str, md_content: str, api_key: str, parent_page_id: str = None) -> str:
    """회의록을 Notion 페이지로 업로드. 페이지 URL 반환."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }

    # 회의록 본문만 추출 (교정/원본 전사 내용 제외)
    main_content = md_content.split("\n---\n\n## 교정된 전사 내용")[0]
    main_content = main_content.split("\n---\n\n## 원본 전사 내용")[0]

    blocks = markdown_to_blocks(main_content.strip())

    # Notion API 100블록 제한
    if len(blocks) > 100:
        blocks = blocks[:100]

    payload = {
        "properties": {
            "title": [{"text": {"content": title}}]
        },
        "children": blocks,
    }
    if parent_page_id:
        payload["parent"] = {"type": "page_id", "page_id": parent_page_id}
    else:
        payload["parent"] = {"type": "page_id", "page_id": parent_page_id} if parent_page_id else None

    # parent가 없으면 워크스페이스 레벨
    if not parent_page_id:
        payload.pop("parent", None)

    resp = requests.post(f"{NOTION_API_URL}/pages", headers=headers, json=payload)
    if resp.status_code in (200, 201):
        page = resp.json()
        url = page.get("url", "")
        print(f"[Notion] 업로드 성공: {url}")
        return url
    else:
        print(f"[Notion] 업로드 실패 ({resp.status_code}): {resp.text[:200]}")
        return ""
