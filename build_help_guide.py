import sqlite3
import re
from collections import deque
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

# for Sony ILCE-9M3
START_URL = "https://helpguide.sony.net/ilc/2380/v1/ja/index.html"
DB_PATH = "helpguide.db"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/137.0 Safari/537.36"
)

COMMIT_INTERVAL = 100


def normalize_url(url: str) -> str:
    p = urlparse(url)

    return p._replace(
        query="",
        fragment=""
    ).geturl()


def is_helpguide_page(url: str) -> bool:
    return url.startswith(
        "https://helpguide.sony.net/ilc/2380/v1/ja/"
    )


def create_db():

    conn = sqlite3.connect(DB_PATH)

    cur = conn.cursor()

    cur.executescript("""
    DROP TABLE IF EXISTS pages;
    DROP TABLE IF EXISTS links;
    DROP TABLE IF EXISTS pages_fts;

    CREATE TABLE pages(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        url TEXT UNIQUE,
        title TEXT,
        content TEXT,
        summary TEXT
    );

    CREATE TABLE links(
        src_page_id INTEGER,
        dst_page_id INTEGER
    );

    CREATE VIRTUAL TABLE pages_fts
    USING fts5(
        title,
        content,
        summary
    );
    """)

    conn.commit()

    return conn


def fetch_html(session, url):

    r = session.get(
        url,
        timeout=30
    )

    r.raise_for_status()

    #r.encoding = "utf-8"

    return r.content.decode(
        "utf-8",
        errors="replace"
    )

def extract_content(html):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    for tag in soup(
        [
            "script",
            "style",
            "noscript"
        ]
    ):
        tag.decompose()

    title = ""

    if soup.title:
        title = soup.title.get_text(
            " ",
            strip=True
        )

    text = soup.get_text("\n")

    text = re.sub(
        r"\n+",
        "\n",
        text
    )

    return title, text


def extract_links(base_url, html):

    soup = BeautifulSoup(
        html,
        "html.parser"
    )

    links = set()

    for a in soup.find_all(
        "a",
        href=True
    ):

        try:

            url = urljoin(
                base_url,
                a["href"]
            )

            url = normalize_url(url)

            links.add(url)

        except Exception:
            pass

    return list(links)


def insert_page(
    conn,
    url,
    title,
    content
):

    cur = conn.cursor()

    cur.execute(
        """
        INSERT OR IGNORE INTO pages(
            url,
            title,
            content,
            summary
        )
        VALUES(
            ?,?,?,?
        )
        """,
        (
            url,
            title,
            content,
            ""
        )
    )


def insert_link(
    conn,
    src_id,
    dst_id
):

    cur = conn.cursor()

    cur.execute(
        """
        INSERT INTO links(
            src_page_id,
            dst_page_id
        )
        VALUES(
            ?,?
        )
        """,
        (
            src_id,
            dst_id
        )
    )


def build_fts(conn):

    cur = conn.cursor()

    cur.execute(
        "DELETE FROM pages_fts"
    )

    cur.execute("""
    INSERT INTO pages_fts(
        rowid,
        title,
        content,
        summary
    )
    SELECT
        id,
        title,
        content,
        summary
    FROM pages
    """)

    conn.commit()


def get_page_count(conn):

    cur = conn.cursor()

    cur.execute(
        "SELECT COUNT(*) FROM pages"
    )

    return cur.fetchone()[0]


def crawl():

    conn = create_db()

    session = requests.Session()

    session.headers.update(
        {
            "User-Agent": USER_AGENT
        }
    )

    visited = set()

    q = deque()

    q.append(
        normalize_url(
            START_URL
        )
    )

    page_commit_counter = 0

    progress = tqdm(
        desc="Crawling",
        unit="page"
    )

    while q:

        url = q.popleft()

        if url in visited:
            continue

        visited.add(url)

        try:

            progress.set_description(
                f"Crawl {url.split('/')[-1][:40]}"
            )

            html = fetch_html(
                session,
                url
            )

            title, content = extract_content(
                html
            )

            insert_page(
                conn,
                url,
                title,
                content
            )

            page_commit_counter += 1

            if page_commit_counter >= COMMIT_INTERVAL:
                conn.commit()
                page_commit_counter = 0

            links = extract_links(
                url,
                html
            )

            for link in links:

                if not is_helpguide_page(
                    link
                ):
                    continue

                if (
                    link not in visited
                    and link not in q
                ):
                    q.append(link)

            progress.update(1)

            progress.set_postfix(
                stored=get_page_count(
                    conn
                ),
                discovered=len(
                    visited
                ) + len(q),
                queued=len(q)
            )

        except Exception as e:

            tqdm.write(
                f"ERROR {url}"
            )

            tqdm.write(
                str(e)
            )

    conn.commit()

    progress.close()

    print()
    print(
        "Building page map..."
    )

    cur = conn.cursor()

    cur.execute(
        """
        SELECT
            id,
            url
        FROM pages
        """
    )

    pages = {
        url: pid
        for pid, url
        in cur.fetchall()
    }

    print(
        f"{len(pages)} pages"
    )

    link_commit_counter = 0

    link_progress = tqdm(
        total=len(pages),
        desc="Links",
        unit="page"
    )

    for url, src_id in pages.items():

        try:

            html = fetch_html(
                session,
                url
            )

            links = extract_links(
                url,
                html
            )

            for link in links:

                dst_id = pages.get(
                    link
                )

                if dst_id:

                    insert_link(
                        conn,
                        src_id,
                        dst_id
                    )

                    link_commit_counter += 1

                    if (
                        link_commit_counter
                        >= COMMIT_INTERVAL
                    ):
                        conn.commit()
                        link_commit_counter = 0

        except Exception as e:

            tqdm.write(
                f"LINK ERROR {url}"
            )

            tqdm.write(
                str(e)
            )

        link_progress.update(1)

    conn.commit()

    link_progress.close()

    print()
    print(
        "Building FTS index..."
    )

    build_fts(conn)

    count = get_page_count(
        conn
    )

    print()
    print(
        f"Done. {count} pages stored."
    )

    conn.close()


if __name__ == "__main__":
    crawl()
