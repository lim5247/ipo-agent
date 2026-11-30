"""IPO 공시 통역사 — Streamlit 화면.

실행 (IPO 에이전트 폴더에서):
    ..\\langchain-basic-course\\.venv\\Scripts\\streamlit.exe run app.py

화면은 보여 주기만 한다.
- 보고서: ipo_agent.make_report (05·07 노트북과 같은 코드). 이미 만든 보고서(reports/*.html)는 LLM 없이 바로 연다.
- 질문하기: ipo_qa.answer (08 노트북). 답마다 근거 원문을 코드가 붙인다.
"""
import json
import os
from pathlib import Path

import streamlit as st

# Streamlit Cloud에서는 키를 앱 설정(Secrets)에 넣는다. 내 컴퓨터에서는 .env를 쓴다 (ipo_agent가 읽음).
try:
    for k in ("DART_API_KEY", "GOOGLE_API_KEY"):
        if k in st.secrets and not os.getenv(k):
            os.environ[k] = st.secrets[k]
except Exception:   # secrets.toml이 없으면 (내 컴퓨터) 그냥 넘어간다
    pass

import ipo_agent as ag   # noqa: E402  (키를 넣은 뒤에 불러야 함)
import ipo_qa as qa      # noqa: E402

REPORTS = Path(__file__).resolve().parent / "reports"

st.set_page_config(page_title="IPO 공시 통역사", page_icon="📄", layout="wide")


def saved_reports():
    return sorted(p.stem for p in REPORTS.glob("*.html"))


def rcept_of(name):
    """보고서에 쓴 공시 접수번호. make_report 결과(reports/_data) → 05 노트북 결과(_report_data.json) 순으로 찾는다."""
    p = REPORTS / "_data" / f"{name}.json"
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))["rcept_no"]
    p = REPORTS / "_report_data.json"
    if p.exists():
        d = json.loads(p.read_text(encoding="utf-8"))
        if name in d:
            return d[name]["rcept_no"]
    return None


def show_report(path):
    html = Path(path).read_text(encoding="utf-8")
    st.download_button("HTML 파일로 저장", html, file_name=Path(path).name, mime="text/html")
    # 보고서 안의 LLM 문장은 report_template.html이 esc()로 이스케이프해서 넣는다
    st.iframe(Path(path), height=1600)


def show_answer(a):
    st.write(a["text"])
    if a["quotes"]:
        with st.expander(f"근거 원문 {len(a['quotes'])}개"):
            for q in a["quotes"]:
                st.markdown(f"> {q['text']}")
                st.caption(q["where"])
    if a["looked"]:
        st.caption("읽은 곳: " + " · ".join(a["looked"]))


def chat(name):
    r = rcept_of(name)
    if not r:
        st.info("이 보고서의 공시 번호를 찾지 못해서 질문을 받을 수 없어요. 보고서를 '새로 만들기'로 다시 만들어 주세요.")
        return
    st.caption("투자설명서 원문에서 답을 찾아요. 서류에 없는 내용은 '못 찾았어요'라고 답하고, 사라·팔라는 판단은 하지 않아요. 한 질문에 10~30초.")
    log = st.session_state.setdefault("chat", {}).setdefault(r, [])
    if not log:
        st.caption("예: 매출은 어디서 제일 많이 나와? · 상장하고 언제 주식이 많이 풀려? · 공모로 모은 돈은 어디에 써?")
    for q, a in log:
        with st.chat_message("user"):
            st.write(q)
        with st.chat_message("assistant"):
            show_answer(a)
    q = st.chat_input(f"{name}에 대해 물어보세요")
    if q:
        with st.chat_message("user"):
            st.write(q)
        with st.chat_message("assistant"):
            with st.spinner("서류에서 찾는 중…"):
                try:
                    a = qa.answer(r, q, [(x, y["text"]) for x, y in log])
                except Exception as e:
                    a = {"status": "failed", "text": f"오류가 났어요 ({type(e).__name__}: {e})", "quotes": [], "looked": []}
            show_answer(a)
        log.append((q, a))


# ---------------------------------------------------------------- 옆 메뉴
with st.sidebar:
    st.header("만들어 둔 보고서")
    st.caption("LLM을 다시 부르지 않고 바로 열어요.")
    names = saved_reports()
    pick = st.radio("회사", names, index=None, label_visibility="collapsed") if names else None
    st.divider()
    st.caption("다루는 공모가 방식: PER (미래 예상 순이익 또는 최근 1년 순이익 × 비교기업 PER). "
               "EV/EBITDA·PBR·스팩·리츠, 공모가 확정 전 서류는 아직 못 다뤄요.")

# ---------------------------------------------------------------- 본문
st.title("IPO 공시 통역사")
st.write("회사 이름을 넣으면 IPO 투자설명서를 읽고, **공모가가 기댄 가정**과 **그 가정을 흔드는 위험**을 쉬운 말로 정리해요. "
         "보고서를 본 뒤에는 궁금한 걸 이어서 물어볼 수 있어요.")
st.caption("투자 권유가 아니에요. 숫자와 원문 인용은 공시에서 코드로 뽑고, 설명 문장은 LLM이 쓰고 코드가 검사해요.")

with st.form("make"):
    col1, col2 = st.columns([3, 1])
    company = col1.text_input("회사 이름", placeholder="예: 시프트업, 엔키화이트햇", label_visibility="collapsed")
    remake = col2.checkbox("새로 만들기", help="이미 만든 보고서가 있어도 다시 만들어요 (2~4분, LLM 사용).")
    go = st.form_submit_button("보고서 보기", type="primary")

if go and company.strip():
    name = company.strip()
    existing = REPORTS / f"{name}.html"
    if existing.exists() and not remake:
        st.info("만들어 둔 보고서를 열어요. 다시 만들려면 '새로 만들기'를 체크하세요.")
        st.session_state["company"] = name
    else:
        with st.status(f"{name} 보고서 만드는 중 (2~4분)…", expanded=True) as status:
            try:
                path, report = ag.make_report(name, log=st.write)
                status.update(label=f"{report['company']} 보고서 완성", state="complete", expanded=False)
                st.session_state["company"] = report["company"]
            except ag.AgentStop as e:
                status.update(label="보고서를 만들 수 없어요", state="error", expanded=True)
                st.warning(str(e))
                st.session_state.pop("company", None)
            except Exception as e:   # 예상 못 한 서류 모양 등
                status.update(label="중간에 오류가 났어요", state="error", expanded=True)
                st.error(f"{type(e).__name__}: {e}")
                st.caption("서류 표 모양이 지금 코드가 아는 것과 달라서일 수 있어요.")
                st.session_state.pop("company", None)
elif pick and pick != st.session_state.get("picked"):
    st.session_state["picked"] = pick
    st.session_state["company"] = pick

name = st.session_state.get("company")
if name and (REPORTS / f"{name}.html").exists():
    st.subheader(name)
    tab_report, tab_chat = st.tabs(["보고서", "질문하기"])
    with tab_report:
        show_report(REPORTS / f"{name}.html")
    with tab_chat:
        chat(name)
