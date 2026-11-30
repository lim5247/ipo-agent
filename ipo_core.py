"""IPO 공시 통역사 — 공통 코드 (LLM 없음)

- 파서: 02 노트북 셀 4를 옮겨 왔다. 위험 항목은 가·나·다 순서가 이어질 때만 새 항목으로 본다 (파두 36번 오류 수정).
- 숫자 뽑기: 03 노트북 셀 4·6·9를 옮겨 왔다. pandas 없이 dict로 돌려준다.
- 보고서: report_template.html 에 데이터를 넣어 HTML 파일로 저장한다.

공시 원문은 data/<접수번호>/<접수번호>.xml 에 미리 받아 둔 것을 쓴다 (01 노트북의 download_document).
"""
import json
import re
import warnings
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"

# =====================================================================
# 1. 파서 (02 노트북 셀 4)
# =====================================================================
RISK_GROUP = re.compile(r"^\d+\s?\.\s*(사업|회사|기타)\s*위험")
ITEM_ORDER = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허고노도로모보소오조초코토포호"
RISK_ITEM = re.compile(rf"^[{ITEM_ORDER}]\s?\.\s*\S")


def clean(s):
    return re.sub(r"\s+", " ", s).strip()


def read_xml(rcept_no):
    raw = (DATA / rcept_no / f"{rcept_no}.xml").read_bytes()
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return raw.decode("utf-8", "ignore")


def cell_text(cell):
    """글자는 <SPAN>으로 쪼개져 있어 그대로 잇고, <P>와 <BR> 경계만 띄운다."""
    for br in cell.find_all("br"):
        br.replace_with(" ")
    for p in cell.find_all("p"):
        p.insert_after(" ")
    return clean(cell.get_text(""))


def own_rows(table):
    return [tr for tr in table.find_all("tr") if tr.find_parent("table") is table]


def own_cells(tr):
    return [c for c in tr.find_all(["th", "td", "te", "tu"]) if c.find_parent("tr") is tr]


def span_of(cell, name):
    digits = re.sub(r"\D", "", cell.get(name) or "")
    return max(int(digits), 1) if digits else 1


def table_grid(table):
    """병합 셀을 펼쳐 2차원 표로 복원한다. (행 목록, 머리글 행 수)"""
    grid, pending, header_rows = [], {}, 0
    for tr in own_rows(table):
        cells_, row, col, i = own_cells(tr), [], 0, 0
        while i < len(cells_) or col in pending:
            if col in pending:
                text, left = pending[col]
                row.append(text)
                if left <= 1:
                    del pending[col]
                else:
                    pending[col] = (text, left - 1)
                col += 1
                continue
            cell = cells_[i]
            i += 1
            text, rows, cols = cell_text(cell), span_of(cell, "rowspan"), span_of(cell, "colspan")
            for _ in range(cols):
                row.append(text)
                if rows > 1:
                    pending[col] = (text, rows - 1)
                col += 1
        if any(row):
            grid.append(row)
            if tr.find_parent("thead") is not None:
                header_rows += 1
    return grid, header_rows


def merge_header(grid, header_rows):
    """머리글이 여러 줄이면 '2023년(E) > 상반기'처럼 열마다 합친다."""
    if header_rows < 2:
        return grid
    width = max(len(r) for r in grid[:header_rows])
    merged = []
    for c in range(width):
        parts = []
        for r in grid[:header_rows]:
            v = r[c] if c < len(r) else ""
            if v and v not in parts:
                parts.append(v)
        merged.append(" > ".join(parts))
    return [merged] + grid[header_rows:]


def is_bold(el):
    return "B" in (el.get("usermark") or "")


TITLE_END = r"(?:위험|사항|미적용|미부여|미반영|범위|교부|방식|요구|설정|변경|필요|가능성|한계)"
BODY_START = (r"(?=당사|본\s|본건|금번|투자자|기관투자자|최근|사이버|동\s|증권|금융|20\d\d|『|「|소수주주|상기|각국|"
              r"한국|국내|공모|신규|수요|우리사주|청약|로봇|글로벌|제품|상장\s?시|향후|$)")
TITLE_CUT = re.compile(rf"^(.{{2,90}}?{TITLE_END}(?!요소))\s*{BODY_START}")


def leading_bold_chars(cell):
    n = 0
    for s in cell.descendants:
        if not isinstance(s, NavigableString) or not s.strip():
            continue
        if not any(is_bold(p) for p in s.parents if p is not cell and p.name):
            break
        n += len(re.sub(r"\s", "", s))
    return n


def cut_after(text, n):
    seen = 0
    for i, ch in enumerate(text):
        if not ch.isspace():
            seen += 1
            if seen == n:
                return text[:i + 1].strip(), text[i + 1:].strip()
    return text.strip(), ""


def looks_like_title(s):
    return len(s) <= 80 and re.search(TITLE_END + r"$", s) is not None


def split_title(line, bold_chars=0):
    """제목과 요약이 붙은 줄을 나눈다. ① 굵은 글씨 경계 → ② 제목 어미 + 본문 시작 패턴 → ③ 그대로."""
    if bold_chars:
        head, tail = cut_after(line, bold_chars)
        if looks_like_title(head):
            return head, tail
    m = TITLE_CUT.match(line)
    if m:
        return m.group(1).strip(), line[m.end(1):].strip()
    m = re.match(r"^(.{2,90}?위험(?!요소))\s+(?=\S)", line)
    if m:
        return m.group(1).strip(), line[m.end():].strip()
    return line, ""


def box_lines(cell):
    bold = leading_bold_chars(cell)
    text = cell_text(cell)
    if not text:
        return []
    if RISK_ITEM.match(text):
        title, rest = split_title(text, bold)
        return [title] + ([rest] if rest else [])
    return [text]


def to_lines(node):
    out = []
    for el in node.children:
        if isinstance(el, NavigableString):
            t = clean(str(el))
            if t:
                out.append(t)
        elif el.name == "table":
            rows = own_rows(el)
            if len(rows) == 1 and len(own_cells(rows[0])) == 1:
                out += box_lines(own_cells(rows[0])[0])
            else:
                grid, header_rows = table_grid(el)
                if grid:
                    out += ["[표] " + " | ".join(r) for r in merge_header(grid, header_rows)]
        elif el.name in ("p", "title"):
            t = clean(el.get_text(""))
            if t:
                out.append(t)
        else:
            out += to_lines(el)
    return out


_DOCS = {}


def parse_document(rcept_no):
    if rcept_no not in _DOCS:
        soup = BeautifulSoup(read_xml(rcept_no), "html.parser")
        toc = []
        for sec in soup.find_all(re.compile(r"^section-\d$")):
            title = sec.find("title")
            if title is None:
                continue
            toc.append({"id": len(toc), "level": int(sec.name[-1]), "title": clean(title.get_text(" ")), "sec": sec})
        _DOCS[rcept_no] = toc
    return _DOCS[rcept_no]


def section_lines(rcept_no, keyword):
    sec = next(s for s in parse_document(rcept_no) if keyword in s["title"].replace(" ", ""))
    return to_lines(sec["sec"])


SENT_END = re.compile(r"(?:(?<=[다요죠음됨함임])|(?<=[다요죠음됨함임]\s))\.(?=\s|$|[가-힣\[\(\"'“‘A-Z])")


def to_sentences(line):
    if line.startswith("[표] "):
        return [line]
    parts, start = [], 0
    for m in SENT_END.finditer(line):
        parts.append(line[start:m.end()].strip())
        start = m.end()
    if line[start:].strip():
        parts.append(line[start:].strip())
    return [p for p in parts if p]


_ITEMS = {}


def split_risk_items(rcept_no):
    """투자위험요소를 위험 항목으로 자른다.
    항목 머리('가.', '나.' ...)는 그룹 안에서 순서가 이어질 때만 새 항목으로 본다.
    (파두 '카. 상장요건 미충족' 안의 '가. 신청일 기준 ...' 같은 조건 목록이 새 항목으로 잘리던 문제 수정)"""
    if rcept_no in _ITEMS:
        return _ITEMS[rcept_no]
    sec = next(s for s in parse_document(rcept_no) if "투자위험요소" in s["title"].replace(" ", ""))
    items, group, expect = [], "", 0
    for line in to_lines(sec["sec"]):
        if RISK_GROUP.match(line):
            group, expect = line[:20], 0
        elif RISK_ITEM.match(line) and expect < len(ITEM_ORDER) and line[0] == ITEM_ORDER[expect]:
            items.append({"no": len(items) + 1, "group": group, "title": line, "lines": []})
            expect += 1
        elif items:
            items[-1]["lines"].append(line)
    for it in items:
        sents = [s for line in it["lines"] for s in to_sentences(line)]
        it["sentences"] = {f"s{i}": s for i, s in enumerate(sents, 1)}
        it["text"] = "\n".join(it["lines"])
        it["location"] = f"{sec['title']} > {it['group']} > {it['title']}"
    _ITEMS[rcept_no] = items
    return items


def norm(s):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", s)


def reference_docs():
    """data/ 에 받아 둔 공시 문서 목록 (공통 문구 비교에 쓴다)"""
    return sorted(p.name for p in DATA.iterdir() if p.is_dir() and (p / f"{p.name}.xml").exists())


COMMON_THRESHOLD = 0.5   # 다른 IPO 서류와 같은 문장이 이 비율 이상이고
COMMON_MAX_UNIQUE = 2    # 이 회사에만 있는 문장이 이 개수 이하면 공통 안내로 본다


def _item_sentences(item):
    # 표 행과 너무 짧은 문장은 비교하지 않는다
    return {norm(s) for s in item["sentences"].values() if not s.startswith("[표]") and len(norm(s)) >= 20}


def boilerplate_stats(rcept_no, refs=None):
    """위험 항목마다 {'ratio': 다른 회사 IPO 서류에 글자 그대로 있는 문장 비율, 'unique': 이 회사에만 있는 문장 수}.
    비율만 보면 '비교기업 선정의 부적합 가능성'처럼 안내 문장 사이에 회사 고유 내용(비교기업 이름, 차이점)이
    여러 문장 들어 있는 항목까지 걸러진다. 그래서 고유 문장 수도 함께 본다."""
    refs = [r for r in (refs or reference_docs()) if r != rcept_no]
    other = set()
    for r in refs:
        for it in split_risk_items(r):
            other |= _item_sentences(it)
    out = {}
    for it in split_risk_items(rcept_no):
        S = _item_sentences(it)
        out[it["no"]] = {"ratio": round(len(S & other) / len(S), 2) if S else 0.0, "unique": len(S - other)}
    return out


def boilerplate_ratio(rcept_no, refs=None):
    return {n: v["ratio"] for n, v in boilerplate_stats(rcept_no, refs).items()}


def is_common(stat):
    return stat["ratio"] >= COMMON_THRESHOLD and stat["unique"] <= COMMON_MAX_UNIQUE


def item_title(item, n=60):
    """보고서에 보일 짧은 제목. 원문 줄에 제목과 본문이 붙어 있으면 제목만 남긴다.
    예: '생산능력 확대 관련 위 험 당사는 제조원가…' → '생산능력 확대 관련 위험'"""
    t = re.sub(r"^\S\s?\.\s*", "", item["title"])
    t = re.sub(r"위\s험", "위험", t)
    m = re.match(r"^(.{4,70}?위험(?!요소)(?:\s?\([^)]{1,30}\))?)(?=\s*\S)(.*)$", t)
    body = re.search(r"\s?(?=본\s?(?:공시서류|증권신고서|건)|당사[는의가]\s|향후\s당사)", t)
    if m and len(m.group(2).strip()) > 10:
        t = m.group(1)
    elif body and body.start() >= 6:
        t = t[:body.start()].strip()
    else:
        t = split_title(t)[0]
    return t if len(t) <= n else t[:n] + "…"


# =====================================================================
# 2. 숫자 뽑기 (03 노트북 셀 4·6·9)
# =====================================================================
UNIT_TO_EOK = {"억원": 1, "백만원": 1 / 100, "천원": 1 / 100_000, "원": 1 / 100_000_000}


def cells(line):
    return [c.strip() for c in line[len("[표] "):].split(" | ")]


def to_num(s):
    s = (s or "").replace(",", "").replace(" ", "")
    m = re.fullmatch(r"\(?(-?\d+(?:\.\d+)?)\)?(?:억원|백만원|원|배|%)?", s)
    if not m:
        return None
    v = float(m.group(1))
    return -v if s.startswith("(") else v


def unit_before(lines, i, look=4):
    for j in range(i - 1, max(i - 1 - look, -1), -1):
        m = re.search(r"단위\s*:\s*(억원|백만원|천원|원)", lines[j])
        if m:
            return m.group(1)
    return None


def label(line):
    return re.sub(r"[\s\[\]ㆍ·]", "", cells(line)[0])


def first_row(lines, pattern, start=0):
    for i in range(start, len(lines)):
        if lines[i].startswith("[표] ") and re.match(pattern, label(lines[i])):
            return i, cells(lines[i])
    return None, None


def value_in(row, kind):
    for c in row[1:]:
        if re.search(rf"{kind}\s*$", c) and to_num(c) is not None:
            return to_num(c)
    # 단위 글자 없이 숫자만 적은 표 (엔키화이트햇 2026: '적용 PER | (F) | 24.86'). '(F)' 같은 기호 칸은 건너뛴다
    for c in row[1:]:
        if re.fullmatch(r"[\d,.\s]+", c.strip()) and to_num(c) is not None:
            return to_num(c)
    return None


def _row_num(row, unit_hint=None):
    """표 한 줄에서 첫 숫자와 단위. '106,595 백만원' 처럼 칸 안에 단위가 있으면 그걸 쓴다."""
    for c in row[1:]:
        c2 = c.replace(" ", "")
        m = re.fullmatch(r"\(?-?[\d,]+(?:\.\d+)?\)?(억원|백만원|천원|원|주|배|%)?", c2)
        if m and re.search(r"\d", c2):
            return to_num(re.sub(r"(억원|백만원|천원|원|주|배|%)$", "", c2)), (m.group(1) or unit_hint)
    return None, None


def _band(row):
    return [int(x.replace(",", "")) for x in re.findall(r"[\d,]{4,}", " ".join(row[1:]))][:2]


def _common_tail(L, out, start):
    """할인율·희망공모가·확정공모가·비교기업 (두 방식 공통)"""
    _, row = first_row(L, r"평가액대비할인율$", start)
    out["할인율"] = next(c for c in row[1:] if "%" in c).replace(" ", "")
    _, row = first_row(L, r"(희망공모가액밴드|공모희망가액밴드)$", start)
    out["희망공모가(원)"] = _band(row)
    _, row = first_row(L, r"확정(주당)?공모가액$", start)
    band = _band(row) if row else []
    out["확정공모가(원)"] = band[0] if band else None   # 아직 수요예측 전이면 '-' (에이엔에이치스트럭쳐 2026)
    text = " ".join(L)
    if not out["확정공모가(원)"]:
        m = re.search(r"확정공모가액[을를]\s*(?:1주당\s*)?([\d,]+)\s*원", text)
        out["확정공모가(원)"] = int(m.group(1).replace(",", "")) if m else None
    m = re.search(r"충족하는\s+([^\[\]]{3,160}?)\s+(?:등\s*)?(?:총\s*)?\d+\s*개사를\s*최종\s*(?:비교기업|비교회사|유사회사)", text)
    names = []
    for c in (re.split(r",\s*|\s및\s", m.group(1)) if m else []):
        c = c.strip()
        if re.fullmatch(r"(Inc|Corp|Ltd|LTD|Co|plc|N\.V|S\.A|AG|SE)\.?", c) and names:   # 'Qualys, Inc.'는 한 회사
            names[-1] += ", " + c
        elif c:
            names.append(c)
    out["비교기업"] = names
    m = re.search(r"(최종\s*선정된\s*(?:\d+\s*개\s*)?(?:비교회사|유사회사|비교기업)[은는][^.]*?니다\.)", text)
    out["비교기업 문장"] = m.group(1) if m else None
    return out


def extract_valuation(rcept_no):
    """IV. 인수인의 의견에서 공모가 계산에 쓰인 숫자.
    방식: 'future' = 미래 예상 순이익을 지금 가치로 낮춰 PER을 곱함 (두산로보틱스, 파두)
          'ltm'    = 최근 1년 실제 순이익에 PER을 곱함 (산일전기, 시프트업, 에이피알)
    이 둘이 아니면 ValueError (예: EV/EBITDA를 쓴 에코프로머티)."""
    L = section_lines(rcept_no, "인수인의의견")
    future = [l for l in L if l.startswith("[표] ") and re.match(r"20\d\d년추정당기순이익$", label(l))]
    i_ltm, ltm_row = first_row(L, r"적용당기순이익$")
    if future:
        out = {"방식": "future", "추정 순이익": []}
        for line in future:
            y = int(re.match(r"(20\d\d)", label(line)).group(1))
            c = next((c for c in cells(line)[1:] if re.search(r"(억원|백만원)\s*$", c)), None)
            if c:
                unit, v = re.search(r"(억원|백만원)", c).group(1), to_num(c)
            else:  # 칸에 단위가 없으면 표 위의 '(단위: 백만원, 주, 원)'에서 (엔키화이트햇 2026)
                unit = unit_before(L, L.index(line), look=6)
                v = next((to_num(x) for x in cells(line)[1:] if to_num(x) is not None), None)
            if v is None or unit not in UNIT_TO_EOK:
                continue
            out["추정 순이익"].append({"연도": y, "억원": round(v * UNIT_TO_EOK[unit], 1)})
        i_per, row = first_row(L, r"적용PER$")
        out["적용 PER"] = value_in(row, "배")
        pv = None
        for line in L[:i_per]:
            if line.startswith("[표] ") and ("현재가치" in label(line) or label(line).endswith("현가")) and "주당" not in label(line):
                for c in cells(line)[1:]:
                    u = re.search(r"(억원|백만원)\s*$", c)
                    if u and to_num(c) is not None:
                        pv = round(to_num(c) * UNIT_TO_EOK[u.group(1)], 1)
                    elif re.fullmatch(r"[\d,.\s]+", c.strip()) and unit_before(L, L.index(line), look=8) in UNIT_TO_EOK:
                        pv = round(to_num(c) * UNIT_TO_EOK[unit_before(L, L.index(line), look=8)], 1)
        out["현재가치(억원)"] = pv
        m = next((re.search(r"([\d.]+)\s*%", c) for line in L if line.startswith("[표] ") and label(line) == "연할인율"
                  for c in cells(line)[1:] if "%" in c), None)
        out["연할인율(%)"] = float(m.group(1)) if m else None
        _, row = first_row(L, r"주당평가(가액|가격)$", i_per)
        out["주당 평가가액(원)"] = value_in(row, "원")
        text = " ".join(L)
        m = re.search(r"주당 평가가액 산출을 위하여[^.]*?적용한 이유는\s*(.+?(?:때문입니다|예상됩니다|입니다)\.)", text)
        out["가정 문장"] = m.group(1) if m else None
        return _common_tail(L, out, 0)

    if ltm_row:
        out = {"방식": "ltm"}
        v, unit = _row_num(ltm_row, unit_before(L, i_ltm, look=6))
        if unit not in UNIT_TO_EOK:
            unit = "원"
        out["적용 순이익(억원)"] = round(v * UNIT_TO_EOK[unit], 1)
        # 적용 순이익이 어떤 기간인지 설명한 주석 (예: '2024년 1분기 기준 최근 4개분기의 당기순이익의 합계')
        note = next((l for l in L[i_ltm:i_ltm + 12] if re.search(r"적용\s*(당기)?순이익[은는]", l)), "")
        m = re.search(r"(적용\s*(?:당기)?순이익[은는].+?니다)(?=\.|\s|$)", note)
        out["가정 문장"] = m.group(1) + "." if m else None
        out["연환산"] = bool(re.search(r"연환산", note))
        _, row = first_row(L, r"적용PER(배수)?$", i_ltm)
        out["적용 PER"], _ = _row_num(row)
        _, row = first_row(L, r"주당평가(가액|가격)$", i_ltm)
        out["주당 평가가액(원)"], _ = _row_num(row)
        return _common_tail(L, out, i_ltm)

    raise ValueError("미래 예상 순이익도, 최근 실적 순이익도 못 찾았어요 (PER이 아닌 방식일 수 있음)")


def year_of(c):
    m = re.search(r"(20\d\d)", c)
    return int(m.group(1)) if m else None


def table_after(L, i):
    j = next(k for k in range(i, len(L)) if L[k].startswith("[표] "))
    unit = unit_before(L, j)
    rows = []
    for k in range(j, len(L)):
        if not L[k].startswith("[표] "):
            break
        rows.append(cells(L[k]))
    # 표 제목 줄('[㈜○○ 추정손익계산서]', '(단위: 백만원)')이 표 안에 들어 있으면 연도가 2개 이상인 줄부터 머리줄로 본다
    h = next((k for k, r in enumerate(rows) if sum(bool(year_of(c)) for c in r[1:]) >= 2), 0)
    if h:
        unit = unit or next((m.group(1) for r in rows[:h] for m in [re.search(r"단위\s*:\s*(억원|백만원|천원|원)", " ".join(r))] if m), None)
        rows = rows[h:]
    return rows[0], rows[1:], unit


def extract_projection(rcept_no):
    """추정 손익계산서: {'매출액': {2023: 670.0, ...}, '영업이익': {...}, '당기순이익': {...}} (억원)"""
    L = section_lines(rcept_no, "인수인의의견")
    i = next(k for k, l in enumerate(L) if "추정 손익계산서" in l)
    header, rows, unit = table_after(L, i + 1)
    years = [None if re.search(r"분기|반기", c) else year_of(c) for c in header]   # '2026년 3분기(A)' 칸은 뺀다
    out = {}
    for r in rows:
        key = re.sub(r"\(.*?\)", "", re.sub(r"\s", "", r[0]))   # '당기순이익(손실)' → '당기순이익' 
        if key in ("매출액", "영업이익", "당기순이익"):
            out[key] = {y: round(to_num(c) * UNIT_TO_EOK[unit], 1)
                        for y, c in zip(years[1:], r[1:]) if y and to_num(c) is not None}
    return out


def is_full_year(h):
    """1년치 칸인지. '2023.01.01~2023.12.31', '2023년 1월 1일~2023년 12월 31일', '2023년 12월말', '제 30 기' 등"""
    if re.search(r"반기|분기|1Q|2Q|3Q", h):
        return False
    dates = re.findall(r"20\d\d\s*[.년]\s*(\d{1,2})\s*[.월]\s*(\d{1,2})", h)
    if len(dates) == 2:
        return [tuple(int(x) for x in d) for d in dates] == [(1, 1), (12, 31)]
    m = re.search(r"20\d\d\s*년\s*(\d{1,2})\s*월\s*말", h)
    if m:
        return int(m.group(1)) == 12
    return True


HIST_KEYS = {"매출액": ("매출액", "매출", "영업수익"), "영업이익": ("영업이익", "영업손실"), "당기순이익": ("당기순이익", "당기순손실")}


def _hist_key(lab):
    lab = re.sub(r"\(.*?\)", "", lab)
    for k, names in HIST_KEYS.items():
        if lab in names or (k != "매출액" and any(lab.startswith(n) for n in names)):
            return k
    return None


def extract_history(rcept_no):
    """요약재무정보의 상장 전 실제 매출·영업이익·당기순이익 (1년치 칸만, 억원).
    머리줄은 첫 칸이 '구분'·'과목'·빈칸이고 둘째 칸부터 연도가 있는 표 줄로 본다."""
    L = section_lines(rcept_no, "요약재무정보")
    header, unit, out = None, None, {}
    for i, line in enumerate(L):
        m = re.search(r"단위\s*:\s*(억원|백만원|천원|원)", line)
        if m:
            unit = m.group(1)
        if not line.startswith("[표] "):
            continue
        row = cells(line)
        first = re.sub(r"\s", "", row[0])
        if re.fullmatch(r"(구분|과목)?(\(단위:.*\))?", re.sub(r"\(단위:(억원|백만원|천원|원)\)>?", "", first)) is not None \
                or first.startswith("구분") or first.startswith("과목") or "구분" in first:
            if sum(bool(year_of(c)) for c in row[1:]) >= 2:
                header = row
                continue
        if not header:
            continue
        if unit is None:   # '(단위: 원)' 표기가 아예 없는 문서 (엔키화이트햇 2026): 숫자가 천만 이상이면 원 단위로 본다
            v0 = [abs(to_num(c)) for c in row[1:] if to_num(c)]
            if not v0 or max(v0) < 1e7:
                continue
            unit = "원"
        key = _hist_key(label(line))
        if key and key not in out:
            vals = {}
            for h, c in zip(header[1:], row[1:]):
                if year_of(h) and is_full_year(h) and to_num(c) is not None:
                    vals[year_of(h)] = round(to_num(c) * UNIT_TO_EOK[unit], 1)
            if vals:
                out[key] = dict(sorted(vals.items()))
        if len(out) == 3:
            break
    return out


# =====================================================================
# 3. 가정 만들기 (숫자만, 문장은 LLM이 쓰지 않는 부분)
# =====================================================================
def eok(v):
    return f"{v:,.0f}억"


def company_facts(rcept_no):
    val, hist = extract_valuation(rcept_no), extract_history(rcept_no)
    sales, op = hist["매출액"], hist.get("영업이익", {})
    last_y = max(sales)
    f = {"method": val["방식"], "valuation": val, "history": hist,
         "last_year": last_y, "last_sales": sales[last_y], "last_op": op.get(last_y)}
    if val["방식"] == "future":
        proj = extract_projection(rcept_no)
        target = max(y["연도"] for y in val["추정 순이익"])
        f.update({
            "projection": proj, "target_year": target,
            "target_sales": proj["매출액"][target], "target_profit": proj["당기순이익"][target],
            "multiple": round(proj["매출액"][target] / sales[last_y], 1),
            "turn_year": min((y for y, v in proj["영업이익"].items() if v > 0), default=None),
            "margin": {y: round(proj["영업이익"][y] / proj["매출액"][y] * 100, 1) for y in proj["매출액"] if y in proj["영업이익"]},
        })
    return f


def _price_note(val):
    p, (lo, hi) = val["확정공모가(원)"], val["희망공모가(원)"]
    return (" (희망 범위보다 높게)" if p > hi else " (희망 범위 맨 위)" if p == hi else
            " (희망 범위 맨 아래)" if p == lo else " (희망 범위보다 낮게)" if p < lo else " (희망 범위 안)")


def _peers_assumption(f):
    val = f["valuation"]
    return {
        "id": "peers",
        "title": f"비교기업 {len(val['비교기업'])}곳처럼 순이익의 {val['적용 PER']:.2f}배 값을 받을 만하다",
        "reason_label": "비교기업 고른 이유",
        "reason_quote": val["비교기업 문장"],
        "reason_src": "IV. 인수인의 의견 > 비교기업 선정",
        "facts": [
            "비교기업: " + ", ".join(val["비교기업"]),
            f"적용 PER: {val['적용 PER']:.2f}배 (비교기업들의 평균)",
            f"1주당 평가가액 {val['주당 평가가액(원)']:,.0f}원에서 {val['할인율']} 깎아 희망공모가를 정함",
            f"확정 공모가: {val['확정공모가(원)']:,}원{_price_note(val)}",
        ],
        "facts_src": "IV. 인수인의 의견",
        "checks": ["비교기업들의 PER 변화", "상장 후 이 회사의 PER"],
    }


def build_assumptions(f):
    """공모가가 기댄 가정. 제목과 숫자는 코드가 만든다."""
    val, hist = f["valuation"], f["history"]
    if f["method"] == "ltm":
        ni = hist.get("당기순이익", {})
        trend = " → ".join(f"{y}년 {eok(v)}" for y, v in ni.items())
        facts = [f"공모가 계산에 쓴 순이익: {eok(val['적용 순이익(억원)'])}" +
                 (" (일부 기간 실적을 1년치로 환산)" if val["연환산"] else " (최근 1년 실제)")]
        if trend:
            facts.append(f"상장 전 해마다 실제 순이익: {trend}")
        facts.append(f"상장 전 마지막 해({f['last_year']}년) 실제 매출: {eok(f['last_sales'])}")
        out = [{
            "id": "keep",
            "title": f"최근 순이익 {eok(val['적용 순이익(억원)'])}을 앞으로도 꾸준히 번다",
            "reason_label": "어떤 순이익?",
            "reason_quote": val["가정 문장"],
            "reason_src": "IV. 인수인의 의견 > 주당 평가가액 산출",
            "facts": facts,
            "checks": [f"상장 후 1년 순이익 vs {eok(val['적용 순이익(억원)'])}", "분기별 순이익 추세"],
        }]
        return out + [_peers_assumption(f)]

    t = f["target_year"]
    used = ", ".join(f"{y['연도']}년 {eok(y['억원'])}" for y in val["추정 순이익"])
    out = [{
        "id": "growth",
        "title": f"{t}년에 매출 {eok(f['target_sales'])}, 순이익 {eok(f['target_profit'])}을 낸다",
        "reason_label": f"왜 {t}년?",
        "reason_quote": val["가정 문장"],
        "reason_src": "IV. 인수인의 의견 > 희망공모가액의 산출",
        "facts": [
            f"공모가 계산에 쓴 예상 순이익: {used}",
            f"상장 전 마지막 해({f['last_year']}년) 실제 매출: {eok(f['last_sales'])}",
            f"{t}년 예상 매출: {eok(f['target_sales'])} (마지막 실제 매출의 {f['multiple']}배)",
        ],
        "checks": ["매년 매출 증가율", f"{t}년 실제 매출 vs 예상 {eok(f['target_sales'])}"],
    }]
    if f["last_op"] is not None and f["last_op"] < 0 and f["turn_year"]:
        m = f["margin"]
        out.append({
            "id": "turnaround",
            "title": f"{f['turn_year']}년에 흑자로 돌아서고, {t}년엔 영업이익률이 {m[t]}%가 된다",
            "reason_label": "회사 예상",
            "reason_quote": None,
            "reason_src": "IV. 인수인의 의견 > 추정 손익계산서",
            "facts": [
                f"상장 전 마지막 해({f['last_year']}년) 실제 영업이익: {eok(f['last_op'])} (손실)",
                "예상 영업이익률: " + " → ".join(f"{y}년 {v}%" for y, v in m.items()),
                f"흑자 전환 예상: {f['turn_year']}년",
            ],
            "checks": [f"{f['turn_year']}년 영업이익이 실제로 흑자인지", "영업이익률 추세"],
        })
    return out + [_peers_assumption(f)]


def flow_steps(val):
    lo, hi = val["희망공모가(원)"]
    if val["방식"] == "ltm":
        head = [{"k": "최근 1년 실제 순이익" + (" (환산)" if val["연환산"] else ""), "v": eok(val["적용 순이익(억원)"])}]
    else:
        yrs = val["추정 순이익"]
        head = [{"k": "회사가 예상한 미래 순이익", "v": " · ".join(f"{y['연도']}년 {eok(y['억원'])}" for y in yrs)},
                {"k": f"지금 가치로 낮춤 (연 {val['연할인율(%)']:.0f}%)" + (" 후 평균" if len(yrs) > 1 else ""),
                 "v": eok(val["현재가치(억원)"])}]
    return head + [
        {"k": "비교기업의 PER을 곱함", "v": f"× {val['적용 PER']:.2f}배"},
        {"k": "1주당 평가가액", "v": f"{val['주당 평가가액(원)']:,.0f}원"},
        {"k": f"{val['할인율']} 깎아서 희망공모가", "v": f"{lo:,}~{hi:,}원"},
        {"k": "확정 공모가" + _price_note(val), "v": f"{val['확정공모가(원)']:,}원", "final": True},
    ]


def chart_data(f):
    """그래프 B. future = 실제 매출 vs 회사 예상 매출, ltm = 해마다 실제 순이익 vs 공모가에 쓴 순이익"""
    val, hist = f["valuation"], f["history"]
    if f["method"] == "ltm":
        bars = [{"y": str(y), "v": v, "kind": "actual"} for y, v in hist.get("당기순이익", {}).items()]
        bars.append({"y": "공모가 기준", "v": val["적용 순이익(억원)"], "kind": "basis", "used": True})
        return {
            "eyebrow": "지금까지와 공모가 기준", "title": "해마다 번 순이익 vs 공모가가 기댄 순이익",
            "lead": "파란 막대는 해마다 실제로 남긴 순이익, ★ 막대는 공모가 계산에 쓴 순이익이에요. "
                    "공모가는 ★ 수준의 순이익이 앞으로도 이어진다는 데 기대고 있어요.",
            "legend": ["상장 전 실제 순이익", None, "공모가 계산에 쓴 순이익"],
            "caption": "단위: 억원 · 실제: 투자설명서 요약재무정보 · 공모가 기준: IV. 인수인의 의견",
            "split": None, "metric": "순이익", "bars": bars,
        }
    used = {y["연도"] for y in val["추정 순이익"]}
    sales, proj = hist["매출액"], f["projection"]["매출액"]
    bars = [{"y": str(y), "v": v, "kind": "actual"} for y, v in sales.items()] + \
           [{"y": f"{y}(예상)", "v": v, "kind": "estimate", "used": y in used} for y, v in proj.items() if y not in sales]
    return {
        "eyebrow": "지금과 예상", "title": "지금 매출 vs 회사가 예상한 매출",
        "lead": "파란 막대는 실제로 번 돈, 빗금 막대는 회사가 앞으로 벌 거라고 예상한 돈이에요. 공모가는 ★ 표시한 해의 예상에 기대고 있어요.",
        "legend": ["상장 전 실제 매출", "회사가 예상한 매출", "공모가 계산에 쓴 해"],
        "caption": "단위: 억원 · 실제: 투자설명서 요약재무정보 · 예상: IV. 인수인의 의견 추정 손익계산서",
        "split": ["실제", "예상"], "metric": "매출", "bars": bars,
    }


# =====================================================================
# 4. 용어 사전 (사람이 쓴다. LLM이 쓰지 않는다)
# =====================================================================
TERMS = {
    "공모가": "상장할 때 처음 파는 주식 한 주의 가격. 청약해서 받는 사람은 이 가격에 산다.",
    "희망공모가": "회사와 증권사가 '이 범위에서 팔겠다'고 미리 제시한 가격대. 기관투자자 주문을 받아 본 뒤 최종 공모가를 정한다.",
    "순이익": "1년 동안 번 돈에서 모든 비용과 세금을 빼고 최종적으로 남은 돈.",
    "영업이익률": "매출 중 영업이익이 차지하는 비율. 24%면 100원어치 팔아 24원이 남는다는 뜻.",
    "영업이익": "본업으로 번 돈에서 본업에 든 비용을 뺀 것. 마이너스면 영업손실, 즉 본업에서 손해를 봤다는 뜻.",
    "흑자": "번 돈이 쓴 돈보다 많아서 이익이 난 상태. 반대는 적자.",
    "할인율": "미래의 돈을 지금 가치로 바꿀 때 깎는 비율. 몇 년 뒤의 100만 원은 지금 100만 원보다 가치가 낮다고 보고 그만큼 낮춘다.",
    "비교기업": "공모가를 정할 때 '이 회사와 비슷하다'며 기준으로 삼은 상장 회사들. 어떤 회사를 고르느냐에 따라 공모가가 달라진다.",
    "PER": "주가가 1주당 순이익의 몇 배인지 나타내는 숫자. 비교기업들이 시장에서 순이익의 몇 배 값을 받는지를 이 회사에 그대로 적용했다.",
    "평가가액": "위 계산으로 나온 회사 가치를 주식 수로 나눈 값. 공모가는 보통 이 값보다 조금 깎아서 정한다.",
    "매출처": "물건을 사 가는 고객 회사. 매출처가 몇 곳에 몰려 있으면 그 고객이 주문을 줄일 때 매출이 크게 흔들린다.",
    "보호예수": "상장 뒤 일정 기간 대주주 등이 주식을 팔지 못하게 묶어 두는 약속. 풀리는 날 주식이 많이 나올 수 있다.",
    "유통물량": "상장 직후 바로 시장에서 사고팔 수 있는 주식 수. 많을수록 상장 초기에 가격이 눌릴 수 있다.",
}

# =====================================================================
# 5. 보고서 HTML
# =====================================================================
TEMPLATE = BASE / "report_template.html"
REPORTS = BASE / "reports"


def render_report(report, out_path=None):
    """report(dict)를 report_template.html에 넣어 HTML 파일로 저장한다."""
    html = TEMPLATE.read_text(encoding="utf-8")
    data = json.dumps(report, ensure_ascii=False).replace("</", "<\\/")
    html = html.replace("/*__REPORT__*/null", data).replace("__TITLE__", f"{report['company']} 공모가 체크")
    out = Path(out_path) if out_path else REPORTS / f"{report['company']}.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return out
