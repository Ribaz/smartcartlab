# social_dashboard/dashboard_social.py
# Operational dashboard for social content entities, relationships, review, and planning.

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from config.settings import APP_TIMEZONE
from dashboard_auth.basic_auth import require_login
from database.articles import get_blog_article_by_id
from database.connections import get_social_connection
from database.posts import (
    get_next_variation_number,
    get_social_post_by_id,
    insert_social_post,
    mark_post_as_published,
    set_post_image,
    update_post_schedule_date,
    update_social_post_status,
)
from social.copywriter import generate_custom_social_post, generate_social_post
from social.post_images import resolve_generated_image_path
from social.publishing import publish_post

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="SmartCartLab Social Dashboard")
require_login(app)
BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR))

LOCAL_TIMEZONE = ZoneInfo(APP_TIMEZONE)
UTC = timezone.utc


ENTITY_TYPES = {
    "articles": "Articles",
    "topics": "Topics",
    "posts": "Posts",
    "prompts": "Image prompts",
    "images": "Images",
}
CALENDAR_COLOR_COUNT = 8


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = str(value).strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(LOCAL_TIMEZONE)


def _display_datetime(value: str | None) -> str:
    parsed = _parse_datetime(value)
    return parsed.strftime("%d/%m/%Y %H:%M") if parsed else ""


def _form_datetime(value: str | None) -> str:
    parsed = _parse_datetime(value)
    return parsed.strftime("%Y-%m-%dT%H:%M") if parsed else ""


def _rows(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with get_social_connection() as connection:
        return [dict(row) for row in connection.execute(sql, params).fetchall()]


def _row(sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    with get_social_connection() as connection:
        row = connection.execute(sql, params).fetchone()
    return dict(row) if row else None


def _decorate_post(post: dict[str, Any]) -> dict[str, Any]:
    post["scheduled_at_display"] = _display_datetime(post.get("scheduled_at"))
    post["published_at_display"] = _display_datetime(post.get("published_at"))
    post["scheduled_at_form"] = _form_datetime(post.get("scheduled_at"))
    return post


def _load_entities(entity: str, search: str = "") -> tuple[list[str], list[dict[str, Any]]]:
    if entity not in ENTITY_TYPES:
        entity = "articles"

    term = f"%{search.strip()}%"

    if entity == "articles":
        rows = _rows(
            """
            SELECT
                a.id,
                a.title,
                a.slug,
                a.link,
                a.pub_date,
                a.lang,
                a.processing_status,
                a.created_at,
                (SELECT COUNT(*) FROM article_topics t WHERE t.article_id = a.id) AS topic_count,
                (SELECT COUNT(*) FROM social_posts p WHERE p.article_id = a.id) AS post_count,
                (SELECT COUNT(*) FROM image_prompts ip WHERE ip.article_id = a.id) AS prompt_count
            FROM blog_articles a
            WHERE a.title LIKE ? OR a.id LIKE ? OR a.slug LIKE ?
            ORDER BY COALESCE(a.pub_date, a.created_at) DESC
            """,
            (term, term, term),
        )
        columns = ["id", "title", "pub_date", "topics", "posts", "prompts"]
        for row in rows:
            row["pub_date_display"] = _display_datetime(row.get("pub_date"))
        return columns, rows

    if entity == "topics":
        rows = _rows(
            """
            SELECT
                t.id,
                t.article_id,
                a.title AS article_title,
                t.topic,
                t.created_at,
                (SELECT COUNT(*) FROM social_posts p WHERE p.topic_id = t.id) AS post_count,
                (SELECT COUNT(*) FROM image_prompts ip WHERE ip.topic_id = t.id) AS prompt_count,
                (SELECT COUNT(*) FROM image_prompts ip JOIN generated_images gi ON gi.prompt_id = ip.id WHERE ip.topic_id = t.id) AS image_count
            FROM article_topics t
            JOIN blog_articles a ON a.id = t.article_id
            WHERE t.topic LIKE ? OR a.title LIKE ?
            ORDER BY t.id DESC
            """,
            (term, term),
        )
        return ["id", "article_title", "topic", "posts", "prompts", "images"], rows

    if entity == "posts":
        rows = _rows(
            """
            SELECT
                p.id,
                p.article_id,
                a.title AS article_title,
                p.topic_id,
                t.topic,
                p.platform,
                p.variation_number,
                p.status,
                p.content,
                p.image_id,
                p.scheduled_at,
                p.published_at,
                p.created_at,
                p.updated_at
            FROM social_posts p
            JOIN blog_articles a ON a.id = p.article_id
            LEFT JOIN article_topics t ON t.id = p.topic_id
            WHERE p.content LIKE ? OR a.title LIKE ? OR COALESCE(t.topic, '') LIKE ? OR p.platform LIKE ?
            ORDER BY p.created_at DESC, p.id DESC
            """,
            (term, term, term, term),
        )
        for row in rows:
            _decorate_post(row)
        return ["id", "platform", "article_title", "topic", "status", "scheduled_at", "content"], rows

    if entity == "prompts":
        rows = _rows(
            """
            SELECT
                ip.id,
                ip.article_id,
                a.title AS article_title,
                ip.topic_id,
                t.topic,
                ip.prompt,
                ip.created_at,
                (SELECT COUNT(*) FROM generated_images gi WHERE gi.prompt_id = ip.id) AS image_count
            FROM image_prompts ip
            JOIN blog_articles a ON a.id = ip.article_id
            JOIN article_topics t ON t.id = ip.topic_id
            WHERE ip.prompt LIKE ? OR a.title LIKE ? OR t.topic LIKE ?
            ORDER BY ip.created_at DESC, ip.id DESC
            """,
            (term, term, term),
        )
        return ["id", "article_title", "topic", "image_count", "created_at", "prompt"], rows

    rows = _rows(
        """
        SELECT
            gi.id,
            gi.article_id,
            a.title AS article_title,
            gi.topic_id,
            t.topic,
            gi.prompt_id,
            ip.prompt,
            gi.provider,
            gi.model,
            gi.width,
            gi.height,
            gi.file_path,
            gi.created_at
        FROM generated_images gi
        JOIN blog_articles a ON a.id = gi.article_id
        JOIN article_topics t ON t.id = gi.topic_id
        JOIN image_prompts ip ON ip.id = gi.prompt_id
        WHERE a.title LIKE ? OR t.topic LIKE ? OR ip.prompt LIKE ? OR gi.file_path LIKE ?
        ORDER BY gi.created_at DESC, gi.id DESC
        """,
        (term, term, term, term),
    )
    return ["id", "article_title", "topic", "prompt_id", "provider", "model", "size", "file_path", "created_at"], rows


def _load_article_map() -> list[dict[str, Any]]:
    articles = _rows(
        """
        SELECT id, title, pub_date
        FROM blog_articles
        ORDER BY COALESCE(NULLIF(pub_date, ''), created_at) DESC
        """
    )
    total = len(articles)
    for position, article in enumerate(articles):
        parsed = _parse_datetime(article.get("pub_date"))
        # Local calendar day, so the calendar cell matches what the reader saw.
        article["pub_date_day"] = parsed.date().isoformat() if parsed else ""
        # Oldest article gets color 0, so existing colors stay put when new articles arrive.
        article["color_index"] = (total - 1 - position) % CALENDAR_COLOR_COUNT
    return articles


def _default_calendar_window(articles: list[dict[str, Any]], today: date) -> tuple[date, date]:
    """From the day before the oldest article to two weeks after the newest one."""
    days = [date.fromisoformat(a["pub_date_day"]) for a in articles if a.get("pub_date_day")]
    if not days:
        return today - timedelta(days=7), today + timedelta(days=20)
    return min(days) - timedelta(days=1), max(days) + timedelta(days=14)


def _load_images_by_article() -> dict[str, list[dict[str, Any]]]:
    images = _rows(
        """
        SELECT id, article_id, topic_id, width, height
        FROM generated_images
        ORDER BY id
        """
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for image in images:
        grouped.setdefault(str(image["article_id"]), []).append(image)
    return grouped


def _load_article_graph(article_id: str | None) -> dict[str, Any] | None:
    if not article_id:
        articles = _load_article_map()
        if not articles:
            return None
        article_id = str(articles[0]["id"])

    article = _row("SELECT * FROM blog_articles WHERE id = ?", (article_id,))
    if not article:
        return None

    topics = _rows(
        "SELECT * FROM article_topics WHERE article_id = ? ORDER BY id",
        (article_id,),
    )
    posts = _rows(
        """
        SELECT p.*, t.topic
        FROM social_posts p
        LEFT JOIN article_topics t ON t.id = p.topic_id
        WHERE p.article_id = ?
        ORDER BY p.topic_id IS NULL, p.topic_id, p.platform, p.id
        """,
        (article_id,),
    )
    prompts = _rows(
        """
        SELECT ip.*, t.topic
        FROM image_prompts ip
        JOIN article_topics t ON t.id = ip.topic_id
        WHERE ip.article_id = ?
        ORDER BY ip.topic_id
        """,
        (article_id,),
    )
    images = _rows(
        """
        SELECT gi.*, ip.prompt
        FROM generated_images gi
        JOIN image_prompts ip ON ip.id = gi.prompt_id
        WHERE gi.article_id = ?
        ORDER BY gi.topic_id, gi.prompt_id, gi.id
        """,
        (article_id,),
    )

    for post in posts:
        _decorate_post(post)

    prompt_by_topic: dict[int, dict[str, Any]] = {int(p["topic_id"]): p for p in prompts}
    images_by_prompt: dict[int, list[dict[str, Any]]] = {}
    for image in images:
        images_by_prompt.setdefault(int(image["prompt_id"]), []).append(image)

    topic_nodes = []
    topic_ids = {int(topic["id"]) for topic in topics}
    for topic in topics:
        topic_id = int(topic["id"])
        topic_posts = [p for p in posts if p.get("topic_id") == topic_id]
        prompt = prompt_by_topic.get(topic_id)
        prompt_images = images_by_prompt.get(int(prompt["id"]), []) if prompt else []
        topic_nodes.append(
            {
                "topic": topic,
                "posts": topic_posts,
                "prompt": prompt,
                "images": prompt_images,
            }
        )

    direct_posts = [p for p in posts if p.get("topic_id") is None or int(p.get("topic_id")) not in topic_ids]

    return {
        "article": article,
        "topics": topic_nodes,
        "direct_posts": direct_posts,
        "all_posts": posts,
        "all_prompts": prompts,
        "all_images": images,
    }


@app.get("/")
def render_dashboard(
    request: Request,
    tab: str = Query(default="entities"),
    entity: str = Query(default="articles"),
    search: str = Query(default=""),
    article_id: str | None = Query(default=None),
    selected_articles: list[str] = Query(default=[]),
    start: str | None = Query(default=None),
    end: str | None = Query(default=None),
    platform: str = Query(default="all"),
):
    if tab not in {"entities", "graph", "review", "calendar"}:
        tab = "entities"

    entity_columns, entity_rows = _load_entities(entity, search)
    articles = _load_article_map()
    graph = _load_article_graph(article_id) if tab == "graph" else None

    posts = _load_entities("posts")[1]
    # Review is the approval queue: only posts waiting for a decision belong here.
    review_posts = [p for p in posts if p.get("status") == "PENDING"]

    if platform != "all":
        review_posts = [p for p in review_posts if p.get("platform") == platform]

    if tab == "review":
        images_by_article = _load_images_by_article()
        for post in review_posts:
            options = images_by_article.get(str(post["article_id"]), [])
            # Images generated for the post's own topic come first.
            post["image_options"] = sorted(
                options,
                key=lambda image: (image["topic_id"] != post.get("topic_id"), image["id"]),
            )

    today = datetime.now(LOCAL_TIMEZONE).date()
    selected = {str(value) for value in selected_articles}
    calendar_articles = [a for a in articles if not selected or str(a["id"]) in selected]

    calendar_start = _parse_datetime(start) if start else None
    calendar_end = _parse_datetime(end) if end else None
    dates_custom = calendar_start is not None or calendar_end is not None

    default_start, default_end = _default_calendar_window(calendar_articles, today)
    window_start = calendar_start.date() if calendar_start else default_start
    window_end = calendar_end.date() if calendar_end else default_end
    if window_end < window_start:
        window_start, window_end = window_end, window_start
    # The cap only protects against manual ranges: a default range must never hide the newest article.
    if dates_custom and (window_end - window_start).days > 90:
        window_end = window_start + timedelta(days=90)

    calendar_posts = posts
    if selected:
        calendar_posts = [p for p in calendar_posts if str(p["article_id"]) in selected]
    if platform != "all":
        calendar_posts = [p for p in calendar_posts if p.get("platform") == platform]

    days = [window_start + timedelta(days=i) for i in range((window_end - window_start).days + 1)]

    response = templates.TemplateResponse(
        request=request,
        name="dashboard_social.html",
        context={
            "tab": tab,
            "entity": entity,
            "entity_types": ENTITY_TYPES,
            "entity_columns": entity_columns,
            "entity_rows": entity_rows,
            "search": search,
            "articles": articles,
            "graph": graph,
            "review_posts": review_posts,
            "platforms": sorted({str(p["platform"]) for p in posts}),
            "platform": platform,
            "selected_articles": selected,
            "calendar_articles": calendar_articles,
            "calendar_posts": calendar_posts,
            "calendar_days": days,
            "window_start": window_start,
            "window_end": window_end,
            "today": today,
            "dates_custom": dates_custom,
        },
    )
    response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


@app.get("/images/{image_id}/file")
def serve_generated_image(image_id: int):
    # The client sends only the id: the path always comes from the DB, never from the request.
    image_path = resolve_generated_image_path(image_id)
    if image_path is None:
        raise HTTPException(status_code=404)

    return FileResponse(image_path)


@app.post("/posts/create")
def create_custom_post(
    article_id: str = Form(...),
    platform: str = Form(...),
    prompt: str = Form(""),
    content: str = Form(""),
):
    article = get_blog_article_by_id(article_id)
    if not article:
        return RedirectResponse(url="/?tab=review&error=article-not-found", status_code=303)

    article_data = dict(article)
    platform = platform.strip().lower()
    if platform not in {"facebook", "mastodon"}:
        return RedirectResponse(url="/?tab=review&error=unsupported-platform", status_code=303)

    manual_content = content.strip()
    custom_prompt = prompt.strip()
    if manual_content:
        post_content = manual_content
    elif custom_prompt:
        post_content = generate_custom_social_post(
            article_title=article_data["title"],
            article_content=article_data["content"],
            article_link=article_data["link"],
            platform=platform,
            user_prompt=custom_prompt,
            language=article_data.get("lang") or "it",
        )
    else:
        post_content = None

    if not post_content:
        return RedirectResponse(url="/?tab=review&error=generation-failed", status_code=303)

    post_id = insert_social_post(
        article_id=article_id,
        platform=platform,
        content=post_content,
        variation_number=get_next_variation_number(article_id, platform),
    )
    logger.info("Created custom PENDING post #%s for article %s.", post_id, article_id)
    return RedirectResponse(url="/?tab=review&saved=1", status_code=303)


@app.post("/posts/{post_id}/approve")
def approve_post(post_id: int):
    update_social_post_status(post_id, status="APPROVED")
    return RedirectResponse(url="/?tab=review", status_code=303)


@app.post("/posts/{post_id}/reject")
def reject_post(post_id: int):
    update_social_post_status(post_id, status="REJECTED")
    return RedirectResponse(url="/?tab=review", status_code=303)


@app.post("/posts/{post_id}/restore")
def restore_rejected_post(post_id: int):
    update_social_post_status(post_id, status="PENDING")
    return RedirectResponse(url="/?tab=review", status_code=303)


@app.post("/posts/{post_id}/update")
def update_post_content(post_id: int, content: str = Form(...), image_id: str = Form("")):
    post = get_social_post_by_id(post_id)
    if not post:
        return RedirectResponse(url="/?tab=review", status_code=303)

    selected_image_id: int | None = None
    if image_id.strip():
        try:
            candidate_id = int(image_id)
        except ValueError:
            return RedirectResponse(url="/?tab=review&error=invalid-image", status_code=303)

        image = _row("SELECT id, article_id FROM generated_images WHERE id = ?", (candidate_id,))
        # A post can only carry an image generated for its own article.
        if not image or str(image["article_id"]) != str(post["article_id"]):
            logger.warning("Image #%s rejected for post #%s.", candidate_id, post_id)
            return RedirectResponse(url="/?tab=review&error=invalid-image", status_code=303)
        selected_image_id = int(image["id"])

    update_social_post_status(post_id, status="PENDING", content=content)
    set_post_image(post_id, selected_image_id)
    return RedirectResponse(url="/?tab=review", status_code=303)


@app.post("/posts/{post_id}/regenerate-topic")
def regenerate_post_from_topic(post_id: int):
    post = get_social_post_by_id(post_id)
    if not post:
        return RedirectResponse(url="/?tab=review", status_code=303)

    data = dict(post)
    topic_id = data.get("topic_id")
    if not topic_id:
        return RedirectResponse(url="/?tab=review&error=no-topic", status_code=303)

    topic_row = _row("SELECT * FROM article_topics WHERE id = ?", (topic_id,))
    article = get_blog_article_by_id(str(data["article_id"]))
    if not topic_row or not article:
        return RedirectResponse(url="/?tab=review&error=topic-context-missing", status_code=303)

    article_data = dict(article)
    generated = generate_social_post(
        article_title=article_data["title"],
        article_content=article_data["content"],
        article_link=article_data["link"],
        topic=topic_row["topic"],
        platform=data["platform"],
        language=article_data.get("lang") or "it",
    )
    update_social_post_status(
        post_id,
        status="PENDING",
        content=generated["content"],
    )
    return RedirectResponse(url="/?tab=review&saved=1", status_code=303)


@app.post("/posts/{post_id}/reschedule")
def reschedule_post(post_id: int, scheduled_at: str = Form(...)):
    update_post_schedule_date(post_id, scheduled_at)
    return RedirectResponse(url="/?tab=calendar", status_code=303)


@app.post("/posts/schedule-approved")
def schedule_approved_posts():
    for platform_name in ("mastodon", "facebook"):
        process_scheduling(platform=platform_name)
    return RedirectResponse(url="/?tab=calendar", status_code=303)


@app.post("/posts/{post_id}/publish-now")
def publish_post_now(post_id: int):
    post = get_social_post_by_id(post_id)
    if not post:
        return RedirectResponse(url="/?tab=review", status_code=303)

    if publish_post(dict(post)):
        mark_post_as_published(post_id)

    return RedirectResponse(url="/?tab=review", status_code=303)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "social_dashboard.dashboard_social:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
    )