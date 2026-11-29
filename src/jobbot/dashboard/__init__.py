"""Local review dashboard (Streamlit): approve, reject or change the resume of decided jobs.

`view.py` and `launch.py` are pure helpers; `app.py` is the Streamlit page. The dashboard never
calls the LLM, never opens a browser and never contacts Indeed (review-dashboard spec BR-2).
"""
