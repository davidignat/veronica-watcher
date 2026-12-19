import json
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from google import genai

SEEN_FILE = Path("seen.json")
USER_AGENT = "VeronicaVinylWatcher/1.0"

DISCOGS_MASTER_ID = 657274  # Temistocle Popa - Muzică din filmul Veronica
OLX_URLS = [
    "https://www.olx.ro/oferte/q-vinil-veronica/",
    "https://www.olx.ro/oferte/q-disc-veronica-electrecord/",
]


def load_seen() -> set[str]:
    if SEEN_FILE.exists():
        return set(json.loads(SEEN_FILE.read_text(encoding="utf-8")))
    return set()


def save_seen(seen: set[str]) -> None:
    SEEN_FILE.write_text(json.dumps(sorted(seen), indent=2), encoding="utf-8")


def fetch_discogs() -> list[dict]:
    """Verifică toate versiunile LP/vinil ale master-ului pe Discogs."""
    items = []
    headers = {"User-Agent": USER_AGENT}
    if token := os.getenv("DISCOGS_TOKEN"):
        headers["Authorization"] = f"Discogs token={token}"

    r = requests.get(
        f"https://api.discogs.com/masters/{DISCOGS_MASTER_ID}/versions",
        headers=headers,
        timeout=20,
    )
    r.raise_for_status()

    for v in r.json().get("versions", []):
        fmt = " ".join(v.get("major_formats", [])).lower()
        if "vinyl" not in fmt:
            continue

        rel_id = v["id"]
        stats_r = requests.get(
            f"https://api.discogs.com/marketplace/stats/{rel_id}",
            headers=headers,
            timeout=20,
        )
        if stats_r.status_code != 200:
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


def fetch_olx() -> list[dict]:
    """Extrage anunțurile recente de pe OLX."""
    items = []
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    }

    for search_url in OLX_URLS:
        try:
            r = requests.get(search_url, headers=headers, timeout=20)
            if r.status_code != 200:
                continue
        except requests.RequestException:
            continue

        soup = BeautifulSoup(r.text, "html.parser")
        for card in soup.select('div[data-cy="l-card"]'):
            link_tag = card.select_one("a[href]")
            title_tag = card.select_one("h4, h6")
            price_tag = card.select_one('p[data-testid="ad-price"]')
            if not link_tag or not title_tag:
                continue

            href = link_tag["href"]
            full_url = href if href.startswith("http") else f"https://www.olx.ro{href}"
            title = title_tag.get_text(strip=True)
            price = price_tag.get_text(strip=True) if price_tag else "Nespecificat"

            items.append({
                "id": f"olx:{full_url.split('?')[0]}",
                "source": "OLX",
                "title": title,
                "price": price,
                "url": full_url,
                "description": title,
            })
    return items


def evaluate_with_ai(item: dict) -> dict:
    """Filtrează anunțul folosind Gemini API (returnează JSON structurat)."""
    if item["source"] == "Discogs":
        # Pe Discogs știm deja că e exact release-ul de vinil
        return {
            "match": True,
            "estimated_condition": "Verifică pe Discogs",
            "reason": "Apărut la vânzare pe Discogs (release exact de vinil).",
        }

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    prompt = f"""
Analizează acest anunț de pe {item['source']} și spune-mi dacă este vorba despre
discul de vinil (LP Electrecord, EDE 01028) cu coloana sonoră "Muzică din filmul Veronica"
(Temistocle Popa).

Reguli stricte:
- Returnează match=false dacă e DVD, VHS, CD, carte, revistă, afiș, jucărie sau alt film.
- Returnează match=false dacă în text scrie explicit că e foarte zgâriat, spart sau fără copertă.
- Returnează match=true dacă pare a fi vinilul Veronica (sau un lot de viniluri care îl include).

Anunț:
Titlu: {item['title']}
Preț: {item['price']}
Descriere: {item['description']}

Răspunde STRICT în format JSON cu cheile:
{{"match": true/false, "estimated_condition": "VG+ / Necunoscut / Slab", "reason": "explicație scurtă în română"}}
"""
    resp = client.models.generate_content(
        model="gemini-2.5-flash",
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    return json.loads(resp.text)


def send_email(matches: list[tuple[dict, dict]]) -> None:
    msg = EmailMessage()
    msg["Subject"] = f"[Vinil Alert] A apărut Veronica LP ({len(matches)} anunț/uri)!"
    msg["From"] = os.environ["GMAIL_USER"]
    msg["To"] = os.environ["EMAIL_TO"]

    lines = ["Am găsit posibile exemplare din vinilul Veronica:\n"]
    for item, verdict in matches:
        lines.append(
            f"- [{item['source']}] {item['title']}\n"
            f"  Preț: {item['price']}\n"
            f"  Stare estimată: {verdict.get('estimated_condition')}\n"
            f"  Motiv AI: {verdict.get('reason')}\n"
            f"  Link: {item['url']}\n"
        )

    msg.set_content("\n".join(lines))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
        smtp.send_message(msg)


def main() -> None:
    seen = load_seen()
    candidates = fetch_discogs() + fetch_olx()
    new_items = [c for c in candidates if c["id"] not in seen]

    matches = []
    for item in new_items:
        seen.add(item["id"])
        try:
            verdict = evaluate_with_ai(item)
            if verdict.get("match"):
                matches.append((item, verdict))
        except Exception as e:
            print(f"Eroare AI pentru {item['url']}: {e}")

    if matches:
        send_email(matches)
        print(f"Trimis email cu {len(matches)} potriviri.")
    else:
        print(f"Verificat {len(new_items)} anunțuri noi. Nicio potrivire.")

    save_seen(seen)


if __name__ == "__main__":
    send_email([({"source": "Test", "title": "Veronica Test", "price": "100 lei", "url": "https://discogs.com"}, {"estimated_condition": "VG+", "reason": "Test notificare"})])
    return
    main()
