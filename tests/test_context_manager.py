"""Interview context: resume and job description from files or pasted text."""
from app.ai.context_manager import MAX_JD_CHARS, ContextManager
from app.ai.prompt_builder import build_chatgpt_primer
from app.config.settings import Settings


def test_pasted_job_description_is_used(tmp_path):
    ctx = ContextManager().build(Settings(job_description_text="Senior Backend Engineer\n\n\n\nGo, Kubernetes   "))
    assert ctx.job_description == "Senior Backend Engineer\n\nGo, Kubernetes"
    primer = build_chatgpt_primer(ctx, "My style")
    assert "## Job description\nSenior Backend Engineer\n\nGo, Kubernetes" in primer


def test_pasted_text_wins_over_file_and_file_is_the_fallback(tmp_path):
    jd_file = tmp_path / "jd.txt"
    jd_file.write_text("From the file", encoding="utf-8")
    cm = ContextManager()
    both = Settings(job_description_file=str(jd_file), job_description_text="From the text box")
    assert cm.build(both).job_description == "From the text box"
    file_only = Settings(job_description_file=str(jd_file), job_description_text="   ")
    assert cm.build(file_only).job_description == "From the file"


def test_pasted_job_description_is_truncated_like_a_file():
    ctx = ContextManager().build(Settings(job_description_text="x" * (MAX_JD_CHARS + 500)))
    assert ctx.job_description == "x" * MAX_JD_CHARS + "\n[...truncated]"


def test_old_settings_without_the_field_load():
    assert Settings.from_dict({"settings_version": 9, "job_description_file": "jd.pdf"}).job_description_text == ""
