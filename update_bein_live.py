import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

TV_GUIDE_URL = "https://www.beinsports.com/en-au/tv-guide"
SOURCE_M3U_URL = "https://mainplaylist.poonamchouhan076.workers.dev/"
OUTPUT_FILE = "bein_live.m3u"
GROUP_TITLE = "✨✦ʟɪᴠᴇ ᴇᴠᴇɴᴛꜱ✦✨"
IST = ZoneInfo("Asia/Kolkata")


def is_slot_active_now(start_str: str, end_str: str, now_ist: datetime) -> bool:
    """Check if current IST time falls inside start–end slot (handles midnight wrap)."""
    try:
        sh, sm = map(int, start_str.split(":"))
        eh, em = map(int, end_str.split(":"))
    except Exception:
        return False

    start_dt = now_ist.replace(hour=sh, minute=sm, second=0, microsecond=0)
    end_dt = now_ist.replace(hour=eh, minute=em, second=0, microsecond=0)

    if end_dt <= start_dt:
        # Midnight crossover (e.g., 22:25 - 00:35)
        if now_ist < start_dt:
            start_dt -= timedelta(days=1)
        else:
            end_dt += timedelta(days=1)

    return (start_dt - timedelta(minutes=5)) <= now_ist <= (end_dt + timedelta(minutes=5))


def scrape_live_events() -> list[dict]:
    now_ist = datetime.now(IST)
    print(f"Checking beIN AU TV Guide at {now_ist.strftime('%Y-%m-%d %H:%M IST')}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            timezone_id="Asia/Kolkata",
            user_agent=(
                "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36"
            ),
        )
        page = context.new_page()
        page.goto(TV_GUIDE_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(4000)

        # Make sure "ALL" tab is active if present
        try:
            all_btn = page.get_by_role("button", name=re.compile(r"^all$", re.I)).first
            if all_btn.is_visible():
                all_btn.click()
                page.wait_for_timeout(2000)
        except Exception:
            pass

        html = page.content()
        browser.close()

    soup = BeautifulSoup(html, "html.parser")
    live_events = []

    for h2 in soup.find_all("h2"):
        ch_name = h2.get_text(strip=True)
        m_ch = re.match(r"beIN\s+SPORTS\s+(\d+)", ch_name, re.I)
        if not m_ch:
            continue
        ch_num = m_ch.group(1)

        section = h2.find_parent(attrs={"class": re.compile(r"bng-my-5")}) or h2.parent
        for slide in section.select('[data-carousel-slide="true"]'):
            # Strict check: red "Live" badge must exist
            badge = slide.find(
                lambda tag: tag.name == "div"
                and "bng-bg-red" in (tag.get("class") or [])
                and tag.get_text(strip=True).lower() == "live"
            )
            if not badge:
                continue

            spans = [s.get_text(strip=True) for s in slide.find_all("span")]
            if len(spans) < 3:
                continue

            title = spans[0]
            start_str, end_str = spans[-2], spans[-1]

            # Time guard: skip stale Live badges from earlier slots
            if not is_slot_active_now(start_str, end_str, now_ist):
                print(f"Skipping stale LIVE badge: {ch_name} | {title} ({start_str}-{end_str})")
                continue

            live_events.append(
                {
                    "channel_num": ch_num,
                    "channel_name": f"BEIN SPORTS {ch_num}",
                    "title": title,
                    "start": start_str,
                    "end": end_str,
                }
            )
            print(f"FOUND LIVE: {ch_name} | {title} ({start_str}-{end_str})")
            break  # One active live event per channel

    return live_events


def parse_m3u_blocks(m3u_text: str) -> list[dict]:
    lines = [ln.strip() for ln in m3u_text.splitlines() if ln.strip()]
    blocks = []
    current = None

    for ln in lines:
        if ln.startswith("#EXTINF:"):
            if current and current.get("url"):
                blocks.append(current)
            current = {"extinf": ln, "props": [], "url": ""}
        elif current is not None:
            if ln.startswith("#"):
                current["props"].append(ln)
            elif not current["url"]:
                current["url"] = ln
                blocks.append(current)
                current = None

    if current and current.get("url"):
        blocks.append(current)
    return blocks


def find_channel_block(blocks: list[dict], ch_num: str) -> dict | None:
    pattern = re.compile(rf"\bBEIN\s+SPORTS\s+{re.escape(ch_num)}\b", re.I)
    matches = [b for b in blocks if pattern.search(b["extinf"])]
    if not matches:
        return None
    # Prefer AU / NITRO entry if multiple exist
    for b in matches:
        if "NITRO" in b["extinf"].upper() or "🇦🇺" in b["extinf"]:
            return b
    return matches[0]


def rebuild_extinf(extinf: str, new_title: str) -> str:
    if re.search(r'group-title="[^"]*"', extinf):
        extinf = re.sub(r'group-title="[^"]*"', f'group-title="{GROUP_TITLE}"', extinf)
    else:
        extinf = extinf.replace("#EXTINF:-1", f'#EXTINF:-1 group-title="{GROUP_TITLE}"', 1)

    if "," in extinf:
        head, _old_name = extinf.rsplit(",", 1)
        return f"{head},{new_title}"
    return f"{extinf},{new_title}"


def main():
    live_events = scrape_live_events()
    resp = requests.get(SOURCE_M3U_URL, timeout=30)
    resp.raise_for_status()
    blocks = parse_m3u_blocks(resp.text)

    out_lines = ["#EXTM3U"]
    for ev in live_events:
        block = find_channel_block(blocks, ev["channel_num"])
        if not block:
            print(f"Channel not found in source M3U: {ev['channel_name']}")
            continue

        display_title = f"{ev['title']} | {ev['channel_name']} [LIVE]"
        out_lines.append(rebuild_extinf(block["extinf"], display_title))
        out_lines.extend(block["props"])
        out_lines.append(block["url"])

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")

    print(f"Saved {OUTPUT_FILE} with {len(live_events)} live event(s).")


if __name__ == "__main__":
    main()
