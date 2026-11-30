"""IPO 공시 통역사 에이전트 — 회사 이름 하나로 보고서까지.

    import ipo_agent
    path, report = ipo_agent.make_report("시프트업")

흐름 (05 노트북과 같은 단계를 한 함수로 이었다):
  1. DART에서 회사 찾기 → IPO 투자설명서 고르기 → 내려받기        [코드]
  2. 공모가 숫자·상장 전 실적 뽑기 → 가정 만들기                  [코드, ipo_core]
  3. 위험 항목 자르기 → 공통 문구 거르기                          [코드, ipo_core]
  4. ① 분류 ② 가정별 위험 번호(3번 다수결) ③ 근거 문장 번호
     ④ 조심할 점 ⑤ 3줄 요약                                       [LLM + 코드 검사]
  5. reports/회사명.html 저장                                     [코드]

정답지(GOLD)와 채점은 여기 없다. 채점은 05·06 노트북에서 한다.
"""
import datetime
import io
import json
import os
import re
import time
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Literal

import requests
from dotenv import load_dotenv
from pydantic import BaseModel, Field

import ipo_core as core

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")                                    # DART_API_KEY
load_dotenv(BASE.parent / "langchain-basic-course" / ".env")  # GOOGLE_API_KEY
DART_KEY = os.getenv("DART_API_KEY", "").strip()
API = "https://opendart.fss.or.kr/api"
DATA = core.DATA
DATA.mkdir(exist_ok=True)   # 클라우드에는 data/가 없을 수 있다

MODEL = "google_genai:gemini-3.5-flash-lite"
VOTES = 3


class AgentStop(Exception):
    """보고서를 만들 수 없을 때. 어느 단계에서 왜 멈췄는지 사람이 읽을 문장으로 담는다."""


# =====================================================================
# 1. DART: 회사 찾기, IPO 서류 고르기, 내려받기 (01 노트북과 같은 방식)
# =====================================================================
def _dart_json(endpoint, **params):
    r = requests.get(f"{API}/{endpoint}", params={"crtfc_key": DART_KEY, **params}, timeout=30)
    r.raise_for_status()
    d = r.json()
    if d.get("status") == "013":
        return {**d, "list": []}
    if d.get("status") != "000":
        raise AgentStop(f"DART 오류 {d.get('status')}: {d.get('message')}")
    return d


_CORPS = None


def _load_corps(refresh=False):
    global _CORPS
    path = DATA / "CORPCODE.xml"
    if refresh or not path.exists():
        r = requests.get(f"{API}/corpCode.xml", params={"crtfc_key": DART_KEY}, timeout=120)
        path.write_bytes(zipfile.ZipFile(io.BytesIO(r.content)).read("CORPCODE.xml"))
    _CORPS = [{k: (it.findtext(k) or "").strip() for k in ("corp_code", "corp_name", "stock_code")}
              for it in ET.parse(path).getroot().iter("list")]


def find_corp(name):
    """이름이 정확히 같은 회사 먼저, 없으면 이름이 들어간 회사. 상장사(종목코드 있음)를 앞에 둔다.
    받아 둔 회사 목록에 없으면 (최근 새로 생긴 회사일 수 있으니) 목록을 한 번 새로 받는다."""
    key = name.replace(" ", "")
    for refresh in (False, True):
        if _CORPS is None or refresh:
            _load_corps(refresh)
        exact = [c for c in _CORPS if c["corp_name"].replace(" ", "") == key]
        hits = exact or [c for c in _CORPS if key in c["corp_name"].replace(" ", "")]
        if hits:
            return sorted(hits, key=lambda c: (c["corp_name"].replace(" ", "") != key, c["stock_code"] == ""))
    return []


def _ymd_plus_months(ymd, months):
    y, m = int(ymd[:4]), int(ymd[4:6]) + months
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    return f"{y:04d}{m:02d}{ymd[6:]}"


def find_ipo_filing(company):
    """IPO 때 낸 서류 중 분석할 문서 하나. 처음 신고서부터 6개월 안의 서류만 IPO로 본다 (나중 유상증자 제외).
    확정 공모가가 적힌 '투자설명서'를 우선하고, 그중 가장 나중 것(기재정정 포함)을 고른다."""
    corps = find_corp(company)
    if not corps:
        raise AgentStop(f"'{company}'라는 회사를 DART에서 찾지 못했어요. 회사 이름을 확인해 주세요.")
    corp = corps[0]
    rows, page = [], 1
    while True:
        d = _dart_json("list.json", corp_code=corp["corp_code"], pblntf_ty="C", bgn_de="20100101",
                       end_de=time.strftime("%Y%m%d"), page_no=page, page_count=100)
        rows += d["list"]
        if page >= int(d.get("total_page") or 1):
            break
        page += 1
    rows.sort(key=lambda r: r["rcept_no"])
    # 투자설명서는 이름만으로 주식(지분증권)인지 채권인지 알 수 없다. 그래서 첫 '증권신고서(지분증권)'를 IPO 시작으로 보고,
    # 그 뒤 6개월 안의 서류만 쓴다 (회사채 투자설명서, 나중 유상증자 제외).
    equity = [r for r in rows if "증권신고서(지분증권)" in r["report_nm"]]
    if not equity:
        raise AgentStop(f"{corp['corp_name']}의 IPO 서류(증권신고서(지분증권))가 DART에 없어요. "
                        "상장 전 회사이거나, 아주 오래전에 상장했거나, 합병으로 상장한 회사일 수 있어요.")
    start, end = equity[0]["rcept_dt"], _ymd_plus_months(equity[0]["rcept_dt"], 6)
    ipo = [r for r in rows if start <= r["rcept_dt"] <= end
           and ("증권신고서(지분증권)" in r["report_nm"] or "투자설명서" in r["report_nm"])
           and "채무" not in r["report_nm"] and "일괄신고" not in r["report_nm"]]
    prospectus = [r for r in ipo if "투자설명서" in r["report_nm"]]
    pick = (prospectus or ipo)[-1]
    return {"corp": corp, "rcept_no": pick["rcept_no"], "doc_name": pick["report_nm"].strip(),
            "doc_date": f"{pick['rcept_dt'][:4]}.{pick['rcept_dt'][4:6]}.{pick['rcept_dt'][6:]}",
            "has_prospectus": bool(prospectus)}


def download_document(rcept_no):
    folder = DATA / rcept_no
    if not (folder / f"{rcept_no}.xml").exists():
        r = requests.get(f"{API}/document.xml", params={"crtfc_key": DART_KEY, "rcept_no": rcept_no}, timeout=120)
        if r.content[:2] != b"PK":
            raise AgentStop(f"문서 {rcept_no}를 내려받지 못했어요: {r.content[:200].decode('utf-8', 'ignore')}")
        zipfile.ZipFile(io.BytesIO(r.content)).extractall(folder)
        main = folder / f"{rcept_no}.xml"
        if not main.exists():   # 본문 파일 이름이 다르면 가장 큰 XML을 본문으로 본다
            max(folder.glob("*.xml"), key=lambda p: p.stat().st_size).rename(main)
    return folder / f"{rcept_no}.xml"


# =====================================================================
# 2. LLM 호출과 검사 도구 (05 노트북 0·5번 셀과 같음)
# =====================================================================
_LLM = None
CALLS = Counter()


def ask(schema, system, user, tries=6):
    """구조화 출력 호출. 분당 호출 제한·서버 오류면 35초 쉬고 다시 (무료 티어)."""
    global _LLM
    if _LLM is None:
        from langchain.chat_models import init_chat_model
        _LLM = init_chat_model(MODEL, temperature=0)
    for n in range(tries):
        try:
            out = _LLM.with_structured_output(schema).invoke([("system", system), ("user", user)])
            CALLS["ok"] += 1
            time.sleep(4)
            return out
        except Exception as e:
            if n < tries - 1 and any(k in f"{type(e).__name__} {e}" for k in (
                    "429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500", "RemoteProtocol", "Connect",
                    "Timeout", "timed out", "disconnected")):
                CALLS["retry"] += 1
                time.sleep(35)
                continue
            raise


NUM = re.compile(r"\d+(?:[.,]\d+)*")
ADVICE = re.compile(r"매수|매도|사세요|파세요|추천|투자하세요|사지\s*마|팔아|사도\s*좋|사야")


def _nums(text):
    return {x.replace(",", "") for x in NUM.findall(text or "")}


def text_problems(text, allowed_text, max_len):
    problems = []
    bad = sorted(_nums(text) - _nums(allowed_text))
    if bad:
        problems.append(f"제공된 자료에 없는 숫자: {bad}. 숫자는 자료에 있는 그대로만 쓴다")
    if ADVICE.search(text):
        problems.append(f"투자 권유 표현: '{ADVICE.search(text).group(0)}'. 사라·팔라는 말을 쓰지 않는다")
    if len(text) > max_len:
        problems.append(f"너무 김 ({len(text)}자). {max_len}자 안으로 줄인다")
    return problems


TERM_HEAD = r"(산업|시장|기술|제품|고객사?|업체|기업|게임|사업)"
TERM = re.compile(rf"([가-힣A-Za-z]{{2,}})\s?{TERM_HEAD}")
VERBAL = r"(거나|고|며|면|서|게|는|은|던|을|를|올|른|운|된|한|할|인|존|슷|의|와|과|로|에|도|가|이|지|럼|나)$"   # 05보다 '나' 추가 ('규모나 사업')
# 둘째·셋째 줄은 05보다 추가: 엔키화이트햇(2026)에서 '비교 대상 기업', '하지만 시장'이 잘못 걸렸다
PLAIN = {"기존", "앞으로", "여러", "모든", "이런", "새로운", "다른", "비슷한", "우리", "해당", "같은", "관련", "비교", "주요", "전체", "회사", "많은",
         "대상", "국내", "해외", "일반", "유사", "동종",
         "하지만", "또한", "그리고", "또는", "특히", "만약", "그래서", "다만", "실제", "게다가"}


def term_problems(text, material):
    """'○○ 산업/시장/기술…'처럼 이름 붙은 말은 원문(자료)에 있는 그대로만. 공모가를 주가로 쓰지 않기."""
    m = re.sub(r"\s", "", material)
    bad = []
    for mod, head in TERM.findall(text or ""):
        if mod in PLAIN or re.search(VERBAL, mod):
            continue
        if re.sub(r"\s", "", mod + head) not in m:
            bad.append(f"{mod} {head}")
    if "주가" in (text or "") and "주가" not in material:
        bad.append("주가")
    return [f"원문에 없는 표현: {bad}. 산업·시장·기술 같은 이름은 원문에 쓰인 말 그대로 쓰고, 공모가를 주가라고 쓰지 않는다"] if bad else []


def retry_loop(make, check, tries=3):
    feedback, problems = "", []
    for n in range(1, tries + 1):
        out = make(feedback)
        problems = check(out) if out is not None else ["출력 형식이 맞지 않음"]
        if not problems:
            return out, n
        feedback = "\n\n이전 답의 문제: " + "; ".join(problems) + "\n고쳐서 다시 답하라."
    return None, problems


def group_name(g):
    return re.sub(r"^\d+\s?\.\s*", "", g).strip()


# =====================================================================
# 3. LLM 단계 ①~⑤ (05 노트북 7·8·11·12·13번 셀과 같은 규칙)
# =====================================================================
CATS = ["산업", "사업", "재무", "공모·주식 유통", "공통 안내"]


class ItemCategory(BaseModel):
    no: int
    category: Literal["산업", "사업", "재무", "공모·주식 유통", "공통 안내"]


class Classification(BaseModel):
    items: list[ItemCategory]


CLASSIFY_SYSTEM = '''너는 IPO 투자설명서의 투자위험요소 항목을 분류한다. 각 번호마다 분류 하나를 고른다.
- 산업: 회사가 속한 산업 전체의 경기, 시장 성장, 경쟁, 규제, 정부 정책
- 사업: 이 회사의 제품, 판매 방식, 고객, 공급망, 생산, 인력, 기술, 보안, 신사업
- 재무: 이 회사의 수익성, 손실, 현금, 부채, 재고, 매출채권, 환율 등 돈과 관련된 상태
- 공모·주식 유통: 이번 공모와 상장 직후 주식 거래에 관한 위험 중 이 회사 사정이 담긴 것 (공모가 산정, 비교기업, 유통물량, 보호예수, 주식 희석, 공모자금 사용, 대주주와의 이해상충)
- 공통 안내: 회사와 상관없이 거의 모든 IPO 서류에 들어가는 법적 안내나 절차 설명 (투자자 판단 요구, 신고서 효력·정정, 청약·배정 절차, 수요예측, 소송 제도, 가격제한폭, 상장 요건, 재무제표 작성 기준일·결산일 이후 변동 미반영, 미래예측진술, 국가 위험·북한, 애널리스트 의견)
모든 번호를 빠짐없이 한 번씩만 분류한다.'''


def classify(ctx):
    items = ctx["items"]
    result = {n: "공통 안내" for n in ctx["common"]}   # 코드가 확정
    todo = set(items) - set(result)
    for _ in range(3):
        if not todo:
            break
        listing = "\n".join(f"{n}. [{group_name(items[n]['group'])}] {core.item_title(items[n], 80)}" for n in sorted(todo))
        out = ask(Classification, CLASSIFY_SYSTEM, f"회사: {ctx['name']}\n\n{listing}")
        for it in (out.items if out else []):
            if it.no in todo:
                result[it.no] = it.category
        todo = set(items) - set(result)
    for n in todo:   # 끝까지 빠진 번호는 원문 그룹으로 정한다
        result[n] = "사업" if "사업" in items[n]["group"] else "재무" if "회사" in items[n]["group"] else "공통 안내"
    return result


class RiskPick(BaseModel):
    risk_nos: list[int] = Field(description="이 가정이 틀릴 수 있는 이유를 직접 말하는 위험 항목 번호 1~3개")


PICK_SYSTEM = '''너는 IPO 공모가가 기댄 가정과, 같은 문서의 투자위험요소를 연결한다.
- 이 가정이 틀릴 수 있는 이유를 직접 말하는 위험 항목만 고른다.
- 매출·이익에 관한 가정이면 그 매출·이익이 줄거나 예상만큼 안 나올 수 있는 이유를 고른다.
- 비교기업·PER에 관한 가정이면 비교기업 선정이나 공모가 산정 방식의 한계를 말하는 항목을 고른다.
- 막연한 경기 위험, 법적 안내, 가정과 상관없는 위험은 고르지 않는다.
- 가장 직접적인 것부터 1~3개. 번호만 고른다.'''


def _first_sentence(item, n=110):
    s = next((v for v in item["sentences"].values() if not v.startswith("[표]")), "")
    return s if len(s) <= n else s[:n] + "…"


def candidates(ctx, a):
    """가정 종류별 후보: 비교기업 가정엔 '공모·주식 유통'만, 매출·이익 가정엔 그 밖의 위험만."""
    cls = ctx["class"]
    if a["id"] == "peers":
        return [n for n in ctx["items"] if cls[n] == "공모·주식 유통"]
    return [n for n in ctx["items"] if cls[n] not in ("공통 안내", "공모·주식 유통")]


def pick_risks(ctx, a):
    items, cand = ctx["items"], candidates(ctx, a)
    if not cand:
        return None, ["후보 위험 항목이 없음"]
    listing = "\n".join(f"{n}. [{ctx['class'][n]}] {core.item_title(items[n])} — {_first_sentence(items[n])}" for n in cand)
    head = f"가정: {a['title']}\n" + (f"가정의 근거(회사 문서): {a['reason_quote']}\n" if a["reason_quote"] else "") + \
           "숫자:\n" + "\n".join(f"- {f}" for f in a["facts"])

    def check(out):
        p = []
        if not 1 <= len(out.risk_nos) <= 3:
            p.append("1~3개를 고른다")
        if len(set(out.risk_nos)) != len(out.risk_nos):
            p.append("같은 번호를 두 번 골랐다")
        wrong = [n for n in out.risk_nos if n not in cand]
        if wrong:
            p.append(f"후보에 없는 번호: {wrong}")
        return p
    return retry_loop(lambda fb: ask(RiskPick, PICK_SYSTEM, f"{head}\n\n위험 항목 후보:\n{listing}{fb}"), check)


def vote(runs):
    """절반 넘게(3번 중 2번 이상) 나온 번호만. 많이 나온 순, 같으면 앞에 나온 순. 최대 3개."""
    cnt, pos = Counter(), {}
    for r in runs:
        for i, n in enumerate(r):
            cnt[n] += 1
            pos.setdefault(n, []).append(i)
    keep = [n for n in cnt if cnt[n] * 2 > len(runs)]
    keep.sort(key=lambda n: (-cnt[n], sum(pos[n]) / len(pos[n])))
    return keep[:3] or runs[0]


class EvidencePick(BaseModel):
    ids: list[str] = Field(description="가정이 틀릴 수 있다는 내용을 가장 직접 말하는 문장 번호 1~2개. 예: ['s8']")


EVIDENCE_SYSTEM = '''너는 위험 항목 원문에서 근거 문장을 고른다.
주어진 가정이 틀릴 수 있다는 내용을 가장 직접 말하는 문장 번호를 1~2개 고른다. 번호만 고른다.'''


def pick_evidence(ctx, a, no):
    item = ctx["items"][no]
    seen, lines = set(), []
    for k, v in item["sentences"].items():
        key = re.sub(r"\s", "", v)
        if not v.startswith("[표]") and key not in seen:
            seen.add(key)
            lines.append(f"[{k}] {v}")
    valid = {l[1:l.index("]")] for l in lines}
    prompt = f"가정: {a['title']}\n위험 항목: {core.item_title(item, 100)}\n\n문장 목록:\n" + "\n".join(lines)

    def check(out):
        p = []
        if not 1 <= len(out.ids) <= 2:
            p.append("1~2개를 고른다")
        wrong = [i for i in out.ids if i not in valid]
        if wrong:
            p.append(f"없는 문장 번호: {wrong}")
        return p
    out, _ = retry_loop(lambda fb: ask(EvidencePick, EVIDENCE_SYSTEM, prompt + fb), check)
    return [{"id": i, "text": item["sentences"][i]} for i in (out.ids if out else [])]   # 인용문은 코드가 원문에서


class Caution(BaseModel):
    text: str = Field(description="금융을 모르는 사람을 위한 조심할 점 2~3문장")


CAUTION_SYSTEM = '''너는 IPO 공시를 금융을 모르는 사람에게 풀어 주는 통역사다. 공모가가 기댄 가정과 그걸 흔드는 위험을 보고 '조심할 점'을 쓴다.
- 2~3문장. 한 문장에 한 가지 내용만. '~해요'체로 쓴다.
- 사라, 팔라, 추천한다 같은 투자 권유는 절대 하지 않는다. '조심하세요', '확인해 보세요'까지만.
- 숫자는 아래 자료에 있는 것을 그대로만 쓴다. 계산하거나 반올림하지 않는다. 숫자가 필요 없으면 쓰지 않는다.
- 원문 문장을 그대로 옮기지 않고 쉬운 말로 바꾼다. 어려운 용어는 피한다.
- 위험 원문에 없는 원인이나 사례를 새로 덧붙이지 않는다. 원문이 말한 위험만 쉬운 말로 옮긴다.
- '공모가'(상장할 때 정한 가격)와 '주가'(상장 뒤 시장 가격)를 섞어 쓰지 않는다. 이 글은 공모가가 기댄 가정에 대한 것이다.'''


def write_caution(a, evidence):
    ev = [e["text"] for quotes in evidence.values() for e in quotes]
    if not ev:
        return None
    material = f"가정: {a['title']}\n숫자:\n" + "\n".join(f"- {f}" for f in a["facts"]) + \
               "\n\n이 가정을 흔드는 위험 (회사 문서 원문):\n" + "\n".join(f"- {t}" for t in ev)
    out, _ = retry_loop(lambda fb: ask(Caution, CAUTION_SYSTEM, material + fb),
                        lambda out: text_problems(out.text, material, 260) + term_problems(out.text, material))
    return out.text if out else None


class Summary(BaseModel):
    lines: list[str] = Field(description="정확히 3줄. 각 줄은 한 문장")


SUMMARY_SYSTEM = '''너는 IPO 공시를 금융을 모르는 사람에게 풀어 주는 통역사다. 보고서 맨 위에 들어갈 3줄 요약을 쓴다.
- 1줄: 공모가가 어떤 숫자(회사가 예상한 미래 실적, 또는 최근 실제 순이익)를 바탕으로 계산됐는지
- 2줄: 상장 전 실제 실적과 그 숫자가 어떤 관계인지 (예상이 실제보다 몇 배인지, 또는 최근에 순이익이 크게 늘었는지)
- 3줄: 그 숫자를 흔드는 위험 한 가지. 회사 문서에도 그 위험이 적혀 있다는 점을 쉬운 말로
- 각 줄은 한 문장, 70자 안팎. '~해요'체.
- 숫자는 자료에 있는 것을 그대로만 쓴다. 계산하거나 반올림하지 않는다.
- 사라, 팔라, 추천한다 같은 투자 권유는 절대 하지 않는다.'''


def write_summary(ctx):
    parts = []
    for a in ctx["assume"]:
        parts.append(f"가정: {a['title']}\n" + "\n".join(f"- {f}" for f in a["facts"]))
        for no in ctx["picks"][a["id"]]:
            parts.append(f"  흔드는 위험: {core.item_title(ctx['items'][no])}")
    material = f"회사: {ctx['name']}\n공모가: {ctx['facts']['valuation']['확정공모가(원)']:,}원\n\n" + "\n".join(parts)

    def check(out):
        p = [] if len(out.lines) == 3 else ["정확히 3줄을 쓴다"]
        for i, line in enumerate(out.lines, 1):
            p += [f"{i}줄: {x}" for x in text_problems(line, material, 110)]
        return p
    out, _ = retry_loop(lambda fb: ask(Summary, SUMMARY_SYSTEM, material + fb), check)
    return out.lines if out else []


# =====================================================================
# 4. 보고서 데이터 (05 노트북 14번 셀과 같음)
# =====================================================================
def build_report(ctx):
    items, val = ctx["items"], ctx["facts"]["valuation"]
    linked, cards = {}, []
    for k, a in enumerate(ctx["assume"], 1):
        risks = []
        for no in ctx["picks"][a["id"]]:
            quotes = ctx["evidence"][a["id"]].get(no) or []
            if not quotes:
                continue
            linked.setdefault(no, f"가정 {k}")
            it = items[no]
            risks.append({"no": no, "label": f"{group_name(it['group'])} {no} · {core.item_title(it)}",
                          "quotes": quotes, "src": f"III. 투자위험요소 > {it['group']} > {it['title'][:2]}"})
        cards.append({**a, "risks": risks, "caution": ctx["caution"][a["id"]]})
    categories = {c: [{"no": n, "title": core.item_title(items[n], 70), "linked": linked.get(n)}
                      for n in sorted(items) if ctx["class"][n] == c] for c in CATS[:4]}
    legal = [{"no": n, "title": core.item_title(items[n], 70),
              "note": f"(다른 IPO 서류와 {ctx['stats'][n]['ratio']:.0%} 같음)" if n in ctx["common"] else ""}
             for n in sorted(items) if ctx["class"][n] == "공통 안내"]
    tags = ["d", "d", "a"]
    r = ctx["filing"]["rcept_no"]
    return {
        "company": ctx["name"], "rcept_no": r, "doc_name": ctx["filing"]["doc_name"], "doc_date": ctx["filing"]["doc_date"],
        "dart_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={r}",
        "offer_price": val["확정공모가(원)"], "peers": val["비교기업"],
        "summary": [{"tag": tags[i], "text": t} for i, t in enumerate(ctx["summary"][:3])],
        "flow": core.flow_steps(val), "chart": core.chart_data(ctx["facts"]), "assumptions": cards,
        "categories": categories, "legal": legal, "total_risks": len(items), "terms": core.TERMS,
        "footer": (f"자동 생성 ({datetime.date.today():%Y-%m-%d}). 숫자와 원문 인용은 공시에서 코드로 뽑았고, "
                   f"3줄 요약·조심할 점·위험 분류·가정과 위험의 연결은 LLM({MODEL.split(':')[-1]})이 쓰고 코드가 검사했습니다. "
                   "투자 권유가 아닙니다."),
    }


# =====================================================================
# 5. 한 번에: 회사 이름 → 보고서
# =====================================================================
def make_report(company, log=print, out_path=None):
    """회사 이름으로 IPO 보고서를 만들어 reports/회사명.html에 저장한다. (경로, 보고서 데이터)를 돌려준다.
    만들 수 없으면 AgentStop(이유)을 낸다. log는 진행 상황을 받는 함수 (Streamlit이면 st.write 등)."""
    if not DART_KEY:
        raise AgentStop(".env 파일의 DART_API_KEY= 뒤에 키를 적어주세요")
    t0, calls0 = time.time(), CALLS["ok"]

    log("1/7 DART에서 IPO 서류 찾는 중")
    filing = find_ipo_filing(company)
    name = filing["corp"]["corp_name"]
    log(f"    {name} · {filing['doc_name']} ({filing['doc_date']}, 접수번호 {filing['rcept_no']})")
    if not filing["has_prospectus"]:
        log("    (투자설명서가 없어 증권신고서를 씀 — 확정 공모가가 없을 수 있어요)")
    download_document(filing["rcept_no"])
    r = filing["rcept_no"]

    log("2/7 공모가 숫자와 가정 뽑는 중 (코드)")
    try:
        facts = core.company_facts(r)
    except ValueError as e:
        raise AgentStop(f"{name}: 공모가 계산 방식을 읽지 못했어요 — {e}. "
                        "지금은 PER 방식(미래 예상 순이익 또는 최근 1년 순이익 × PER)만 다뤄요.") from e
    except (KeyError, StopIteration, TypeError) as e:
        raise AgentStop(f"{name}: 공모가 표나 재무 표 모양이 예상과 달라 숫자를 못 뽑았어요 ({type(e).__name__}: {e}).") from e
    if not facts["valuation"].get("확정공모가(원)"):
        raise AgentStop(f"{name}: 확정 공모가를 찾지 못했어요 (아직 공모가가 정해지지 않은 서류일 수 있어요).")
    assume = core.build_assumptions(facts)
    log(f"    방식: {'미래 예상형' if facts['method'] == 'future' else '최근 실적형'} · 가정 {len(assume)}개")

    log("3/7 위험 항목 자르기, 공통 문구 거르기 (코드)")
    items = {i["no"]: i for i in core.split_risk_items(r)}
    if not items:
        raise AgentStop(f"{name}: 투자위험요소 항목을 찾지 못했어요.")
    stats = core.boilerplate_stats(r, core.reference_docs())
    common = {n for n, s in stats.items() if core.is_common(s)}
    log(f"    위험 항목 {len(items)}개 중 공통 안내 {len(common)}개")
    ctx = {"name": name, "filing": filing, "facts": facts, "assume": assume, "items": items,
           "stats": stats, "common": common}

    log("4/7 ① 위험 항목 분류 (LLM)")
    ctx["class"] = classify(ctx)

    log(f"5/7 ② 가정마다 흔드는 위험 고르기 (LLM, {VOTES}번 다수결)")
    ctx["picks"] = {}
    for a in assume:
        runs = []
        for _ in range(VOTES):
            out, _ = pick_risks(ctx, a)
            runs.append(out.risk_nos if out else [])
        ctx["picks"][a["id"]] = vote(runs)
        log(f"    {a['title']} → {ctx['picks'][a['id']]}")

    log("6/7 ③ 근거 문장 ④ 조심할 점 (LLM + 검사)")
    ctx["evidence"], ctx["caution"] = {}, {}
    for a in assume:
        ctx["evidence"][a["id"]] = {no: pick_evidence(ctx, a, no) for no in ctx["picks"][a["id"]]}
        ctx["caution"][a["id"]] = write_caution(a, ctx["evidence"][a["id"]])

    log("7/7 ⑤ 3줄 요약, 보고서 저장")
    ctx["summary"] = write_summary(ctx)
    report = build_report(ctx)
    path = core.render_report(report, out_path)
    data_dir = core.REPORTS / "_data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / f"{name}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    empty = [a["id"] for a in report["assumptions"] if not a["risks"] or not a["caution"]]
    log(f"완료: {path.name} · LLM {CALLS['ok'] - calls0}번 · {(time.time() - t0) / 60:.1f}분"
        + (f" · 검증 못 통과한 빈 칸: {empty}" if empty else ""))
    return path, report


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    for company in sys.argv[1:]:
        try:
            make_report(company)
        except AgentStop as e:
            print("멈춤:", e)
