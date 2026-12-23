# ruff: noqa: E501  (the texts of the made-up pages are easier to read in one piece)
"""ACC-02: which pages are a site's own invitation to guest authors. All pages are made up."""

from __future__ import annotations

import pytest

from prospector.extractors.guest_page import NEEDED, invitation_score, is_invitation


def page(title: str, *paragraphs: str, head: str = "") -> str:
    body = "".join(f"<p>{p}</p>" for p in paragraphs)
    return (
        f"<html><head><title>{title} | Example</title>{head}</head>"
        f"<body><nav>Home Blog Write for us</nav><main><h1>{title}</h1>{body}</main></body></html>"
    )


ARTICLE = '<script type="application/ld+json">{"@type": "BlogPosting", "headline": "x"}</script>'

INVITATIONS = {
    "short": ("/write-for-us/", page("Write for Us", "We accept guest posts on SEO. Send your pitch to a@b.co.")),
    "contribute": ("/contribute/", page("Contribute", "Our magazine welcomes contributions from teachers. "
        "Submit your draft by e-mail. Articles should be 800 to 1,200 words.")),
    "plain heading": ("/p/12/", page("Join our writers", "Would you like to write for our blog? We are "
        "looking for guest authors who know gardening. All posts must be original.")),
    "with prices": ("/guest-post/", page("Submit a Guest Post", "We publish guest articles about travel. "
        "Your article must be unique. A publishing fee of $40 applies.")),
    "sells posts too": ("/write-for-us/", page("Write For Us", "We welcome guest writers. Send us your "
        "article idea. Your post should have 1000+ words. Sponsored posts: order now.")),
    "built as a blog post": ("/2023/05/write-for-us/", page("Write for us", "Want to contribute to our blog? "
        "Email your topic. We review every submission within a week.", head=ARTICLE)),
    "guest post guidelines": ("/guidelines/", page("Guest Post Guidelines", "Submitted articles must follow "
        "these rules. Include a short bio. Send your draft as a Google Doc.")),
    "explains a little first": ("/write-for-us/", page("Write for Us", "Guest posting helps you reach new "
        "readers. We are always looking for contributors. Submit your article below.")),
    "tech site": ("/write-for-us-technology/", page("Write for Us Technology", "We accept guest posts on AI "
        "and software. Please send your article to us. Content must not be published elsewhere.")),
    "editorial": ("/submissions/", page("Submissions", "We're open to pitches from freelance writers. "
        "Pitch us your story in three sentences. The editorial team replies within two weeks.")),
}  # fmt: skip

OTHER_PAGES = {
    "explains it": ("/blog/what-is-guest-posting/", page("What is Guest Posting?", "Guest posting means "
        "writing an article for another website. A good site gives you a dofollow link. Most blogs accept "
        "guest posts for free.", head=ARTICLE)),
    "how-to": ("/blog/how-to-write-a-guest-post/", page("How to Write a Guest Post That Gets Accepted",
        "First find blogs. Then send your pitch to the editor. Your article should be original and have "
        "1,000 words.", head=ARTICLE)),
    "list of sites": ("/blog/guest-post-sites/", page("150+ Guest Posting Sites for 2025", "Here is a list of "
        "websites that accept guest posts. Submit your article to these blogs.", head=ARTICLE)),
    "agency": ("/services/guest-posting/", page("Guest Posting Services", "We publish your content on "
        "high-authority sites. Our guest post service includes outreach. Get a quote today. Our clients "
        "love us.")),
    "shop": ("/buy-guest-posts/", page("Buy Guest Posts", "Order guest posts on real sites. Add to cart. "
        "Send us your article and we place your links on DA 50 sites.")),
    "code": ("/contributors/", page("Contributors", "These people contributed to the project. Fork the "
        "repository on GitHub and open a pull request. We welcome contributions.")),
    "code guide": ("/docs/contributing/", page("Contributing", "We welcome contributions! Read the code of "
        "conduct, then submit a pull request. Bug reports are welcome too.")),
    "donations": ("/contribute/", page("Contribute", "Your donation helps us. We welcome contributions of any "
        "size. All donations are tax-deductible.")),
    "search": ("/search/guest-post/", page("Search results for: write for us", "Submit your article. Write for "
        "us. 12 results.")),
    "soft 404": ("/write-for-us/", page("Page not found", "The page doesn't exist. Try the home page.")),
    "home page": ("/write-for-us/", page("Example Inc", "We build software for dentists. Book a demo.")),
    "closed": ("/write-for-us/", page("Write for us", "We are no longer accepting guest posts. Thank you to "
        "all who sent us their articles.")),
    "job": ("/careers/writer/", page("Content Writer", "Full-time. Salary by agreement. Send your resume and "
        "cover letter. You will write articles for our blog.")),
    "news": ("/blog/team-update/", page("Our summer update", "We hired two people. Our guest authors wrote ten "
        "articles this year.")),
    "category": ("/category/guest-posts/", page("Guest Posts", "Ten tips for runners. How I lost weight. My "
        "first marathon.")),
}  # fmt: skip


@pytest.mark.parametrize("name", INVITATIONS)
def test_invitations(name) -> None:
    path, html = INVITATIONS[name]
    score, signs = invitation_score(f"https://example.com{path}", html)
    assert score >= NEEDED, signs


@pytest.mark.parametrize("name", OTHER_PAGES)
def test_other_pages(name) -> None:
    path, html = OTHER_PAGES[name]
    score, signs = invitation_score(f"https://example.com{path}", html)
    assert score < NEEDED, signs


def test_the_menu_does_not_make_a_page_an_invitation() -> None:
    html = "<nav>Write for us. We accept guest posts. Submit your article.</nav><main><p>Shoes.</p></main>"
    assert not is_invitation("https://example.com/shoes/", html)
