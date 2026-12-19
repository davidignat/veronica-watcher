import json
import os
import re
import smtplib
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from google import genai
from google.genai import types

SEEN_FILE = Path("seen.json")
MODEL_NAME = "gemini-3.5-flash-lite"
USER_AGENT = "VeronicaVinylWatcher/2.1"
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ro-RO,ro;q=0.9,en;q=0.8",
}

DISCOGS_MASTER_ID = 657274  # Temistocle Popa - Muzică din filmul Veronica

OLX_URLS = [
    "https://www.olx.ro/oferte/q-vinil-veronica/",
    "https://www.olx.ro/oferte/q-disc-veronica-electrecord/",
]
OKAZII_URLS = [
    "https://www.okazii.ro/cautare/vinil+veronica.html",
    "https://www.okazii.ro/cautare/veronica+electrecord.html",
]
TARGULCARTII_URLS = [
    "https://www.targulcartii.ro/cauta/veronica?c=discuri-vinil",
    "https://www.targulcartii.ro/cauta/ede%2001028",
]
PUBLI24_URLS = [
    "https://www.publi24.ro/anunturi/?q=vinil+veronica",
]
ANTICARIAT_URSU_URLS = [
    "https://anticariat-ursu.ro/index.php?route=product/search&search=veronica%20vinil",
]

# Domenii de arhivă/informaționale pe care le ignorăm la căutarea pe Google
IGNORED_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "wikipedia.org",
    "imdb.com",
    "cinemagia.ro",
    "spotify.com",
    "music.apple.com",
    "discogs.com",  # Discogs e verificat deja separat prin API
)


def load_seen() -> set[str]:
    if SEEN_FILE.exists():
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    return set()


def save_seen(seen: set[str]) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2), encoding="utf-8")


def safe_get(url: str, headers: dict | None = None, timeout: int = 20) -> requests.Response | None:
    try:
        r = requests.get(url, headers=headers or BROWSER_HEADERS, timeout=timeout, allow_redirects=True)
        if r.status_code == 200:
            return r
    except requests.RequestException as e:
        print(f"[WARN] GET eșuat pentru {url}: {e}")
    return None


def fetch_page_text(url: str, max_chars: int = 2500) -> str:
    """Descarcă pagina produsului și extrage textul curat pentru analiza AI."""
    r = safe_get(url, timeout=15)
    if not r:
        return ""
    soup = BeautifulSoup(r.text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "footer", "nav"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    return text[:max_chars]


# -------------------------
# 1. DISCOGS (API oficial)
# -------------------------
def fetch_discogs() -> list[dict]:
    items = []
    headers = {"User-Agent": USER_AGENT}
    if token := os.getenv("DISCOGS_TOKEN"):
        headers["Authorization"] = f"Discogs token={token}"

    r = safe_get(f"https://api.discogs.com/masters/{DISCOGS_MASTER_ID}/versions", headers=headers)
    if not r:
        return items

    for v in r.json().get("versions", []):
        fmt = " ".join(v.get("major_formats", [])).lower()
        if "vinyl" not in fmt:
            continue

        rel_id = v["id"]
        stats_r = safe_get(f"https://api.discogs.com/marketplace/stats/{rel_id}", headers=headers)
        if not stats_r:
            continue

        stats = stats_r.json()
        num_for_sale = stats.get("num_for_sale", 0)
        if num_for_sale > 0:
            lowest = stats.get("lowest_price") or {}
            price_str = f"{lowest.get('value', '?')} {lowest.get('currency', '')}".strip()
            items.append({
                "id": f"discogs:{rel_id}:{num_for_sale}:{price_str}",
                "source": "Discogs",
                "title": f"{v.get('title')} ({v.get('catno')}, {v.get('released')})",
                "price": price_str,
                "url": f"https://www.discogs.com/sell/release/{rel_id}",
                "description": f"{num_for_sale} exemplare la vânzare pe Discogs, cel mai mic preț: {price_str}.",
            })
    return items


# -------------------------
# 2. OLX.ro
# -------------------------
def fetch_olx() -> list[dict]:
    items = []
    for search_url in OLX_URLS:
        r = safe_get(search_url)
        if not r:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for card in soup.select('div[data-cy="l-card"]'):
            link_tag = card.select_one("a[href]")
            title_tag = card.select_one("h4, h6")
            price_tag = card.select_one('p[data-testid="ad-price"]')
            if not link_tag or not title_tag:
                continue
            full_url = urljoin("https://www.olx.ro", link_tag["href"]).split("?")[0]
            items.append({
                "id": f"olx:{full_url}",
                "source": "OLX",
                "title": title_tag.get_text(strip=True),
                "price": price_tag.get_text(strip=True) if price_tag else "Nespecificat",
                "url": full_url,
                "description": "",
            })
    return items


# -------------------------
# 3. Okazii.ro
# -------------------------
def fetch_okazii() -> list[dict]:
    items = []
    for search_url in OKAZII_URLS:
        r = safe_get(search_url)
        if not r:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for link in soup.select("a[href*='-a'][title], .list-item a[href], .item-title a[href]"):
            href = link.get("href", "")
            title = link.get("title") or link.get_text(strip=True)
            if not href or not title or "veronica" not in title.lower():
                continue
            full_url = urljoin("https://www.okazii.ro", href).split("?")[0]
            items.append({
                "id": f"okazii:{full_url}",
                "source": "Okazii",
                "title": title,
                "price": "Vezi pe site",
                "url": full_url,
                "description": "",
            })
    return items


# -------------------------
# 4. Târgul Cărții
# -------------------------
def fetch_targulcartii() -> list[dict]:
    items = []
    for search_url in TARGULCARTII_URLS:
        r = safe_get(search_url)
        if not r:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for link in soup.select("a[href]"):
            href = link.get("href", "")
            title = link.get_text(strip=True)
            if not title or "veronica" not in (title + " " + href).lower():
                continue
            if "/cauta/" in href or href.startswith("#") or "vinil" not in href.lower():
                continue
            full_url = urljoin("https://www.targulcartii.ro", href).split("?")[0]
            items.append({
                "id": f"targulcartii:{full_url}",
                "source": "TargulCartii",
                "title": title,
                "price": "Vezi pe site",
                "url": full_url,
                "description": "",
            })
    return items


# -------------------------
# 5. Publi24.ro & Anticariat Ursu
# -------------------------
def fetch_publi24_and_ursu() -> list[dict]:
    items = []
    sources = [
        ("Publi24", "https://www.publi24.ro", PUBLI24_URLS),
        ("AnticariatUrsu", "https://anticariat-ursu.ro", ANTICARIAT_URSU_URLS),
    ]
    for name, base, urls in sources:
        for search_url in urls:
            r = safe_get(search_url)
            if not r:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for link in soup.select("a[href]"):
                href = link.get("href", "")
                title = link.get_text(strip=True)
                if len(title) < 6 or "veronica" not in title.lower():
                    continue
                full_url = urljoin(base, href).split("?")[0]
                if full_url == search_url.split("?")[0]:
                    continue
                items.append({
                    "id": f"{name.lower()}:{full_url}",
                    "source": name,
                    "title": title,
                    "price": "Vezi pe site",
                    "url": full_url,
                    "description": "",
                })
    return items


# -------------------------
# 6. Google Search Discovery (via Gemini Grounding)
# -------------------------
def resolve_redirect(url: str) -> str:
    """Rezolvă URL-urile de redirect din Gemini grounding către URL-ul real."""
    if "grounding-api-redirect" not in url:
        return url
    try:
        r = requests.head(url, headers=BROWSER_HEADERS, allow_redirects=True, timeout=10)
        return r.url.split("?")[0]
    except requests.RequestException:
        return url


def fetch_google_discovery(client: genai.Client) -> list[dict]:
    """Folosește Gemini + Google Search pentru a descoperi listări pe site-uri necunoscute."""
    items = []
    query_prompt = (
        'Caută pe Google anunțuri active de vânzare (în stoc) pentru discul de vinil LP '
        'Electrecord "Muzică din filmul Veronica" (Temistocle Popa, EDE 01028). '
        'Caută pe magazine de viniluri, anticariate, site-uri de anunțuri din România sau eBay. '
        'Ignoră DVD-urile, CD-urile, cărțile și paginile cu stoc epuizat.'
    )
    try:
        resp = client.models.generate_content(
            model=MODEL_NAME,
            contents=query_prompt,
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())]
            ),
        )
    except Exception as e:
        print(f"[WARN] Google Search Grounding indisponibil: {e}")
        return items

    candidates = getattr(resp, "candidates", None) or []
    if not candidates:
        return items

    meta = getattr(candidates[0], "grounding_metadata", None)
    chunks = getattr(meta, "grounding_chunks", None) or []

    for chunk in chunks:
        web = getattr(chunk, "web", None)
        if not web or not getattr(web, "uri", None):
            continue
        real_url = resolve_redirect(web.uri)
        if any(domain in real_url.lower() for domain in IGNORED_DOMAINS):
            continue
        items.append({
            "id": f"google:{real_url}",
            "source": "GoogleDiscovery",
            "title": getattr(web, "title", None) or real_url,
            "price": "Vezi pe site",
            "url": real_url,
            "description": "",
        })
    return items


# -------------------------
# 7. Evaluare AI (Gemini Structured JSON)
# -------------------------
def evaluate_with_ai(client: genai.Client, item: dict) -> dict:
    if item["source"] == "Discogs":
        return {
            "match": True,
            "price_found": item["price"],
            "estimated_condition": "Verifică pe Discogs",
            "reason": "Exemplar activ pe Discogs (release exact de vinil).",
        }

    # Extragem textul real al paginii pentru a verifica stocul, prețul și starea
    page_text = fetch_page_text(item["url"])
    context_text = page_text or item.get("description") or item["title"]

    prompt = f"""
Analizează această pagină/anunț de pe {item['source']} și decide dacă este o ofertă ACTIVĂ
pentru discul de vinil (LP Electrecord, EDE 01028) cu coloana sonoră "Muzică din filmul Veronica" (Temistocle Popa).

Reguli stricte (returnează match=false dacă oricare e adevărată):
1. Este DVD, VHS, CD (inclusiv ediția CD 2011), casetă, carte, revistă, afiș, păpușă sau alt album.
2. Produsul este "stoc epuizat", "indisponibil", "vândut", "arhivat" sau e doar un articol/blog/catalog fără buton de cumpărare.
3. În descriere scrie clar că discul e foarte zgâriat, crăpat, sare acul sau nu are copertă.

Returnează match=true DOAR dacă pare un anunț/produs activ de vânzare pentru vinilul Veronica
(sau un lot de viniluri care îl include) și nu e declarat distrus.

Sursă: {item['source']}
Titlu: {item['title']}
Preț inițial: {item['price']}
URL: {item['url']}
Text extras din pagină:
{context_text}

Răspunde STRICT în format JSON cu cheile:
{{"match": true/false, "price_found": "prețul găsit în pagină sau Nespecificat", "estimated_condition": "VG+ / NM / Bună / Necunoscut / Slab", "reason": "explicație scurtă în română"}}
"""
    resp = client.models.generate_content(
        model=MODEL_NAME,
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    return json.loads(resp.text)


# -------------------------
# 8. Notificare Email
# -------------------------
def send_email(matches: list[tuple[dict, dict]]) -> None:
    msg = EmailMessage()
    msg["Subject"] = f"[Vinil Alert] A apărut Veronica LP ({len(matches)} anunț/uri)!"
    msg["From"] = os.environ["GMAIL_USER"]
    msg["To"] = os.environ["EMAIL_TO"]

    lines = ["Am găsit posibile exemplare ACTIVE din vinilul Veronica:\n"]
    for item, verdict in matches:
        price = verdict.get("price_found") or item["price"]
        lines.append(
            f"- [{item['source']}] {item['title']}\n"
            f"  Preț: {price}\n"
            f"  Stare estimată: {verdict.get('estimated_condition')}\n"
            f"  Motiv AI: {verdict.get('reason')}\n"
            f"  Link: {item['url']}\n"
        )

    msg.set_content("\n".join(lines))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
        smtp.send_message(msg)


def deduplicate_by_url(items: list[dict]) -> list[dict]:
    unique = {}
    for item in items:
        key = item["url"].rstrip("/").lower()
        if key not in unique:
            unique[key] = item
    return list(unique.values())


def main() -> None:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    seen = load_seen()

    raw_candidates = (
        fetch_discogs()
        + fetch_olx()
        + fetch_okazii()
        + fetch_targulcartii()
        + fetch_publi24_and_ursu()
        + fetch_google_discovery(client)
    )
    candidates = deduplicate_by_url(raw_candidates)
    new_items = [c for c in candidates if c["id"] not in seen]

    print(f"Total candidați găsiți: {len(candidates)} | Noi (nevăzuți): {len(new_items)}")

    matches = []
    for item in new_items:
        try:
            verdict = evaluate_with_ai(client, item)
            seen.add(item["id"])
            print(f"  -> [{item['source']}] match={verdict.get('match')} | {item['title'][:60]} | {verdict.get('reason')}")
            if verdict.get("match"):
                matches.append((item, verdict))
        except Exception as e:
            print(f"[ERR] Eroare AI pentru {item['url']}: {e}")

    if matches:
        send_email(matches)
        print(f"Trimis email cu {len(matches)} potriviri.")
    else:
        print("Nicio potrivire nouă.")

    save_seen(seen)


if __name__ == "__main__":
    main()
