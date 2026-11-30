# IPO 공시 통역사 에이전트

IPO 투자설명서(DART)를 읽고, **공모가가 기댄 가정**과 **그 가정을 흔드는 위험**을 금융을 잘 모르는 사람도 알 수 있게 정리한다. 보고서를 본 뒤 궁금한 것을 이어서 물어볼 수 있다. 투자 권유가 아니다.

- 화면: `app.py` (Streamlit)
- 보고서 만들기: `ipo_agent.make_report("회사 이름")`
- 이어서 묻기: `ipo_qa.answer(접수번호, 질문)`
- 공통 코드: `ipo_core.py` (파서, 공모가 숫자 뽑기, 가정 만들기)
- 만든 과정과 실험 기록: `01`~`08` 노트북, [구조와_만든_과정.md](구조와_만든_과정.md)

숫자·그래프·원문 인용은 코드가, 위험 고르기와 쉬운 말 옮기기는 LLM(Gemini)이 맡고 코드가 검사한다.

## 실행

```
pip install -r requirements.txt
streamlit run app.py
```

키: `.env` 또는 Streamlit Secrets에 `DART_API_KEY`, `GOOGLE_API_KEY`.

다트비 8기 스터디.
