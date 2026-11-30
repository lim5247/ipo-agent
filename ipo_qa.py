"""보고서를 본 뒤 이어서 묻는 질문에 답하기.

    import ipo_qa
    ans = ipo_qa.answer("20240701000547", "상장하고 언제 주식이 많이 풀려?")
    ans["text"], ans["quotes"]

흐름 (지어내지 않도록 02·04의 원칙을 그대로 쓴다):
  1. [LLM] 목차와 위험 항목 목록을 보고 읽을 곳을 고른다 (최대 3곳씩)
  2. [코드] 고른 곳의 원문을 문장 번호를 붙여 준다. 길면 질문과 겹치는 낱말이 많은 부분만
  3. [LLM] 답을 쓰고 근거 문장 번호를 단다. 서류에 없으면 '못 찾음'
  4. [코드] 검사: 없는 번호, 근거 문장에 없는 숫자, 사라·팔라는 말 → 이유를 알려 주고 다시 (최대 3번)
     인용문은 코드가 원문에서 그대로 붙인다.
"""
import re

from pydantic import BaseModel, Field

import ipo_core as core
from ipo_agent import ask, retry_loop, _nums, download_document

MAX_CHARS = 9000        # 한 번에 LLM에 주는 원문 길이
CHUNK_LINES = 25        # 긴 섹션을 이 줄 수씩 잘라 고른다


# =====================================================================
# 1. 읽을 곳 목록 (섹션 + 위험 항목)
# =====================================================================
_INDEX = {}


def doc_index(rcept_no):
    """{'sections': [{id, title, lines}], 'risks': {no: item}}. 투자위험요소는 섹션 대신 위험 항목 단위로 준다."""
    if rcept_no in _INDEX:
        return _INDEX[rcept_no]
    toc = core.parse_document(rcept_no)
    sections, risk_level, path = [], None, {}
    for s in toc:
        path = {lv: t for lv, t in path.items() if lv < s["level"]}
        path[s["level"]] = s["title"]
        # '1. 회사의 개요'처럼 같은 이름이 여러 부에 있어서 윗 제목을 붙인다 (맨 위 '제1부' 같은 단계는 빼고 두 단계까지)
        title = " > ".join(path[lv] for lv in sorted(path)[-2:])
        if risk_level is not None and s["level"] > risk_level:
            continue                       # 투자위험요소 아래 '1. 사업위험' 등은 위험 항목으로 대신
        risk_level = s["level"] if "투자위험요소" in s["title"].replace(" ", "") else None
        if risk_level is not None:
            continue
        lines = core.to_lines(s["sec"])
        # 하위 섹션이 있는 큰 섹션(예: 'II. 사업의 내용')은 하위 섹션과 겹치므로 목록에서 뺀다
        nxt = next((c for c in toc if c["id"] > s["id"]), None)
        if nxt is not None and nxt["level"] > s["level"]:
            continue
        if lines:
            sections.append({"id": len(sections), "title": title, "lines": lines})
    risks = {i["no"]: i for i in core.split_risk_items(rcept_no)}
    _INDEX[rcept_no] = {"sections": sections, "risks": risks}
    return _INDEX[rcept_no]


class Where(BaseModel):
    section_ids: list[int] = Field(description="읽을 목차 번호 0~3개")
    risk_nos: list[int] = Field(description="읽을 위험 항목 번호 0~3개")


WHERE_SYSTEM = '''너는 IPO 투자설명서에서 질문의 답이 있을 곳을 고른다.
목차(S번호)와 투자위험요소 항목(R번호) 목록을 보고, 답이 있을 가능성이 높은 곳을 목차 0~3개, 위험 항목 0~3개 고른다.
- 매출처·제품·사업 내용은 사업의 내용 쪽, 공모가 계산은 인수인의 의견, 자금 쓰임은 자금의 사용목적,
  상장 후 주식이 풀리는 일정(보호예수, 유통가능물량)은 공모개요·주주·기타위험 쪽에 있는 경우가 많다.
- 번호만 고른다.'''


def pick_where(idx, question, history):
    listing = "\n".join(f"S{s['id']}. {s['title']} ({sum(map(len, s['lines'])):,}자)" for s in idx["sections"]) + \
        "\n\n" + "\n".join(f"R{n}. {core.item_title(it, 70)}" for n, it in idx["risks"].items())
    prev = "".join(f"이전 질문: {q}\n" for q, _ in history[-2:])
    valid_s, valid_r = {s["id"] for s in idx["sections"]}, set(idx["risks"])

    def check(out):
        p = []
        bad = [i for i in out.section_ids if i not in valid_s] + [n for n in out.risk_nos if n not in valid_r]
        if bad:
            p.append(f"목록에 없는 번호: {bad}")
        if not out.section_ids and not out.risk_nos:
            p.append("적어도 한 곳은 고른다")
        if len(out.section_ids) > 3 or len(out.risk_nos) > 3:
            p.append("각각 3개까지만")
        return p
    out, _ = retry_loop(lambda fb: ask(Where, WHERE_SYSTEM, f"{prev}질문: {question}\n\n목록:\n{listing}{fb}"), check)
    return out


# =====================================================================
# 2. 원문에 문장 번호 붙이기 (길면 질문과 겹치는 부분만)
# =====================================================================
def _bigrams(text):
    t = re.sub(r"[^0-9A-Za-z가-힣]", "", text)
    return {t[i:i + 2] for i in range(len(t) - 1)}


def build_material(idx, where, question):
    """[(문장번호, 문장, 위치)]. 섹션은 CHUNK_LINES줄씩 잘라 질문과 겹치는 낱말이 많은 순으로, 전체 MAX_CHARS 안에서."""
    q = _bigrams(question)
    pieces = []   # (점수, 위치, [문장])
    for n in where.risk_nos:
        it = idx["risks"][n]
        sents = list(it["sentences"].values())
        pieces.append((10 ** 6, f"III. 투자위험요소 > {core.item_title(it, 50)}", sents))   # 고른 위험 항목은 먼저
    for sid in where.section_ids:
        s = idx["sections"][sid]
        for k in range(0, len(s["lines"]), CHUNK_LINES):
            chunk = s["lines"][k:k + CHUNK_LINES]
            sents = [x for line in chunk for x in core.to_sentences(line)]
            score = len(q & _bigrams(" ".join(chunk)))
            pieces.append((score, s["title"], sents))
    pieces.sort(key=lambda p: -p[0])
    out, used = [], 0
    for _, where_name, sents in pieces:
        for x in sents:
            if used + len(x) > MAX_CHARS:
                break
            out.append((f"[{len(out) + 1}]", x, where_name))
            used += len(x)
        if used >= MAX_CHARS:
            break
    return out


# =====================================================================
# 3. 답 쓰기 + 검사
# =====================================================================
class Answer(BaseModel):
    found: bool = Field(description="주어진 원문에 질문의 답이 있으면 true")
    text: str = Field(description="금융을 모르는 사람을 위한 답 1~4문장. 답이 없으면 빈 문자열")
    cite: list[int] = Field(description="답의 근거가 된 원문 문장 번호 1~4개. 답이 없으면 빈 리스트")


ANSWER_SYSTEM = '''너는 IPO 투자설명서를 금융을 모르는 사람에게 풀어 주는 통역사다. 주어진 원문 문장만 보고 질문에 답한다.
- 원문에 답이 없으면 found=false로 두고 지어내지 않는다. 짐작하거나 일반 상식으로 채우지 않는다.
- 1~4문장, '~해요'체. 어려운 용어는 쉬운 말로 풀어 쓴다. 원문의 '당사', '동사'는 '이 회사'로 바꿔 쓴다.
- 숫자는 근거 문장에 있는 그대로 쓴다. 계산하거나 단위를 바꾸거나 반올림하지 않는다.
- 근거가 된 문장 번호를 cite에 1~4개 넣는다. 답의 숫자는 모두 cite한 문장에 있어야 한다.
- '사도 돼?', '오를까?' 같은 질문에는 판단하지 않는다. 판단은 하지 않는다고 짧게 말하고, 원문에서 그 판단에 필요한 위험이나 사실을 알려 준다.
- 사라, 팔라, 추천한다는 말은 절대 쓰지 않는다.'''

ADVICE_QA = re.compile(r"사세요|파세요|사도\s*좋|사는\s*게\s*좋|파는\s*게\s*좋|추천(해요|합니다|드려요)|투자하세요|매수하세요|매도하세요")


def write_answer(question, material, history):
    by_no = {int(k.strip("[]")): (s, w) for k, s, w in material}
    text = "\n".join(f"{k} {s}" for k, s, _ in material)
    prev = "".join(f"이전 질문: {q}\n이전 답: {a}\n" for q, a in history[-2:])

    def check(out):
        p = []
        if not out.found:
            return p
        if not out.text.strip():
            p.append("found=true인데 답이 비어 있음")
        bad = [n for n in out.cite if n not in by_no]
        if bad:
            p.append(f"없는 문장 번호: {bad}")
        if not 1 <= len(out.cite) <= 4:
            p.append("근거 문장 번호를 1~4개 단다")
        cited = " ".join(by_no[n][0] for n in out.cite if n in by_no)
        extra = sorted(_nums(out.text) - _nums(cited + " " + question))
        if extra:
            p.append(f"근거 문장에 없는 숫자: {extra}. 숫자는 cite한 문장에 있는 그대로만 쓰고, 그 문장 번호를 cite에 넣는다")
        if ADVICE_QA.search(out.text):
            p.append(f"투자 권유 표현: '{ADVICE_QA.search(out.text).group(0)}'")
        if len(out.text) > 400:
            p.append(f"너무 김 ({len(out.text)}자). 400자 안으로")
        return p
    out, info = retry_loop(lambda fb: ask(Answer, ANSWER_SYSTEM, f"{prev}질문: {question}\n\n원문:\n{text}{fb}"), check)
    return out, info, by_no


def answer(rcept_no, question, history=()):
    """{'status': 'ok'|'not_found'|'failed', 'text', 'quotes': [{'text','where'}], 'looked': [읽은 곳]}"""
    download_document(rcept_no)   # 클라우드에 서류가 없으면 DART에서 받는다
    idx = doc_index(rcept_no)
    history = list(history)
    where = pick_where(idx, question, history)
    if where is None:
        return {"status": "failed", "text": "어디를 읽어야 할지 고르지 못했어요. 질문을 조금 바꿔 주세요.", "quotes": [], "looked": []}
    looked = [idx["sections"][i]["title"] for i in where.section_ids] + \
             [f"위험 {n}. {core.item_title(idx['risks'][n], 40)}" for n in where.risk_nos]
    material = build_material(idx, where, question)
    out, info, by_no = write_answer(question, material, history)
    if out is None:
        return {"status": "failed", "text": "답을 만들었지만 원문과 맞는지 확인하지 못해서 보여 드리지 않아요. (" + "; ".join(info) + ")",
                "quotes": [], "looked": looked}
    if not out.found:
        return {"status": "not_found", "text": "서류에서 이 질문의 답을 찾지 못했어요.", "quotes": [], "looked": looked}
    quotes = [{"text": by_no[n][0], "where": by_no[n][1]} for n in out.cite]   # 인용문은 코드가 원문에서
    return {"status": "ok", "text": out.text, "quotes": quotes, "looked": looked, "tries": info}
