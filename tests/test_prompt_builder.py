from app.ai.context_manager import ContextManager, InterviewContext, read_document
from app.ai.prompt_builder import PromptCache, build_system_prompt, build_user_prompt
from app.capture.caption_buffer import CapturedQuestion
from app.config.settings import Settings


def test_system_prompt_contains_format_and_context():
    ctx = InterviewContext(company="Acme Pay", industry="Fintech", tech_stack="React, AWS Lambda",
                           resume="Senior Engineer at Foo Corp 2019-2024: built Stripe integration.",
                           job_description="We need payments experience.")
    p = build_system_prompt(ctx, "standard")
    assert "Acme Pay" in p and "Fintech" in p and "React, AWS Lambda" in p
    assert "Foo Corp" in p and "payments experience" in p
    assert "**Technical depth**" in p
    assert "45–75 seconds" in p
    assert "Never invent employers" in p


def test_answer_modes_change_length():
    ctx = InterviewContext()
    assert "15–30 seconds" in build_system_prompt(ctx, "short")
    assert "90–120 seconds" in build_system_prompt(ctx, "detailed")
    assert "45–75 seconds" in build_system_prompt(ctx, "bogus")


def test_no_resume_forbids_claims():
    p = build_system_prompt(InterviewContext(), "standard")
    assert "Not provided" in p


def test_user_prompt_contains_question_and_context_only():
    q = CapturedQuestion(text="Jane: How does memoization work?", paragraphs=[],
                         context="You: I worked on React apps.")
    up = build_user_prompt(q)
    assert "How does memoization work?" in up
    assert "I worked on React apps." in up
    assert up.index("Earlier in the conversation") < up.index("latest words")


def test_prompt_cache_reuses_until_context_changes():
    cache = PromptCache()
    a = InterviewContext(company="A")
    p1 = cache.get(a, "standard")
    assert cache.get(InterviewContext(company="A"), "standard") is p1
    assert cache.get(InterviewContext(company="B"), "standard") != p1
    assert "15–30" in cache.get(InterviewContext(company="B"), "short")


def test_context_manager_reads_and_caches(tmp_path):
    resume = tmp_path / "resume.md"
    resume.write_text("Jane Doe\n\n\n\nBuilt payment systems", encoding="utf-8")
    s = Settings(resume_file=str(resume), company_name=" Acme ")
    cm = ContextManager()
    ctx = cm.build(s)
    assert ctx.company == "Acme"
    assert "Built payment systems" in ctx.resume
    assert "\n\n\n" not in ctx.resume
    assert cm.build(s).resume == ctx.resume


def test_read_document_missing_and_truncation(tmp_path):
    assert read_document(tmp_path / "nope.txt", 100) == ""
    f = tmp_path / "long.txt"
    f.write_text("x" * 500, encoding="utf-8")
    out = read_document(f, 100)
    assert out.startswith("x" * 100) and out.endswith("[...truncated]")
