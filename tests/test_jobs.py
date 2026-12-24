import pytest

from app.jobs import parse_job_url, url_key


@pytest.mark.parametrize("url, ats, company, job_id", [
    ("https://boards.greenhouse.io/acme/jobs/4012345?gh_src=abc", "greenhouse", "acme", "4012345"),
    ("https://job-boards.greenhouse.io/acme/jobs/4012345", "greenhouse", "acme", "4012345"),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=777", "greenhouse", "acme", "777"),
    ("https://careers.acme.com/open-roles?gh_jid=555", "greenhouse", "acme", "555"),
    ("https://jobs.lever.co/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/apply", "lever", "acme",
     "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/Remote-USA/Software-Engineer_R12345",
     "workday", "acme", "R12345"),
    ("https://acme.wd1.myworkdayjobs.com/Careers/job/NYC/SWE-II_JR-0042/apply", "workday", "acme", "JR-0042"),
    ("https://jobs.ashbyhq.com/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/application", "ashby", "acme",
     "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"),
    ("https://jobs.smartrecruiters.com/Acme/743999-backend-engineer", "smartrecruiters", "Acme", "743999"),
    ("https://www.example.com/careers/123", "other", "example", ""),
])
def test_parse_job_url(url, ats, company, job_id):
    info = parse_job_url(url)
    assert (info.ats, info.company, info.job_id) == (ats, company, job_id)


def test_url_key_ignores_noise():
    a = url_key("https://boards.greenhouse.io/acme/jobs/1?utm_source=li&gh_src=x#app")
    b = url_key("http://www.boards.greenhouse.io/acme/jobs/1/")
    assert a == b == "boards.greenhouse.io/acme/jobs/1"


def test_url_key_keeps_job_param_and_strips_apply():
    assert url_key("https://acme.com/jobs?gh_jid=5&utm_x=1") == "acme.com/jobs?gh_jid=5"
    assert url_key("https://jobs.lever.co/acme/abc/apply") == url_key("https://jobs.lever.co/acme/abc")
    assert (url_key("https://acme.wd5.myworkdayjobs.com/en-US/Ext/job/X/T_R1/apply")
            == url_key("https://acme.wd5.myworkdayjobs.com/Ext/job/X/T_R1"))


def test_empty():
    assert url_key("") == ""
    assert parse_job_url("").url_key == ""


def test_clean_http_url():
    from app.jobs import clean_http_url
    assert clean_http_url("jobs.lever.co/acme/x") == "https://jobs.lever.co/acme/x"
    assert clean_http_url("localhost:8000/job") == "https://localhost:8000/job"
    assert clean_http_url(" HTTP://a.com ") == "HTTP://a.com"
    assert clean_http_url("") == ""
    for bad in ("javascript:alert(1)", "JavaScript:x", "file:///etc/passwd", "data:text/html,x", "https://"):
        with pytest.raises(ValueError):
            clean_http_url(bad)


def test_workday_company_from_site_segment():
    from app.jobs import parse_job_url
    u = "https://united.wd5.myworkdayjobs.com/United_Airlines/job/GGN---Gurugram-DLF-Downtown/Intern---Data-Analytics_GGN00002711-2"
    assert (parse_job_url(u).company, parse_job_url(u).job_id) == ("United Airlines", "GGN00002711-2")
    assert parse_job_url("https://acme.wd1.myworkdayjobs.com/en-US/External/job/Remote/Engineer_R123").company == "acme"
    assert parse_job_url("https://acme.wd1.myworkdayjobs.com/Acme_Careers/job/X/Y_R9").company == "acme"
