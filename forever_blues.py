"""Forward Blizzard's WoW: Forever forum posts (US) to a Discord webhook.
Usage: python forever_blues.py [--dry-run]    Needs env DISCORD_WEBHOOK_URL unless dry run."""
import hashlib, html, json, os, re, sys, time, urllib.request
from html.parser import HTMLParser

BASE = "https://us.forums.blizzard.com/en/wow"
GROUP = BASE + "/groups/blizzard-tracker/posts.json"
WATCH_TOPICS = [2403040]  # launch hotfix thread; new replies AND edits are caught
STATE = "state.json"
MAX_PARTS = 5

def request(url, data=None):
    headers = {"User-Agent": "guild-forever-blues/1.0", "Content-Type": "application/json"}
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 3:
                raise
            time.sleep(int(e.headers.get("Retry-After") or 5) + 1)

def get(url):
    return json.loads(request(url))

class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.out, self.depth = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in ("ul", "ol"): self.depth += 1
        elif tag == "li": self.out.append("\n" + "  " * max(self.depth - 1, 0) + "- ")
        elif tag in ("p", "br"): self.out.append("\n")
        elif tag in ("h1", "h2", "h3", "h4"): self.out.append("\n**")
    def handle_endtag(self, tag):
        if tag in ("ul", "ol"): self.depth -= 1
        elif tag in ("h1", "h2", "h3", "h4"): self.out.append("**\n")
        elif tag == "p": self.out.append("\n")
    def handle_data(self, d):
        if d.strip(): self.out.append(d.replace("\n", " "))

def to_text(cooked):
    p = Text(); p.feed(cooked)
    t = "".join(p.out)
    t = re.sub(r"- \s*\n+\s*", "- ", t)
    return re.sub(r"\n\s*\n+", "\n\n", t).strip()

def chunks(text, size=1900):
    out, cur = [], ""
    for line in text.split("\n"):
        while len(line) > size:
            cut = line.rfind(" ", 0, size)
            cut = cut if cut > 0 else size
            if cur: out.append(cur); cur = ""
            out.append(line[:cut]); line = line[cut:].lstrip()
        if len(cur) + len(line) + 1 > size:
            out.append(cur); cur = ""
        cur += line + "\n"
    out.append(cur)
    return [c.strip() for c in out if c.strip()]

def forever_categories():
    cats = get(BASE + "/site.json")["categories"]
    ids = {c["id"] for c in cats if "forever" in c["name"].lower()}
    ids |= {c["id"] for c in cats if c.get("parent_category_id") in ids}
    if not ids: sys.exit("No Forever categories found. Blizzard may have changed the forum.")
    return ids

def candidates():
    ids = forever_categories()
    found = set()
    data = get(GROUP)
    for p in (data if isinstance(data, list) else data["posts"]):
        cat = p.get("category_id") or (p.get("topic") or {}).get("category_id")
        if cat in ids: found.add(p["id"])
    for t in WATCH_TOPICS:
        stream = get(f"{BASE}/t/{t}.json")["post_stream"]["stream"]
        found.update(stream[-3:])
    return sorted(found)

def send(hook, content):
    body = {"content": content, "allowed_mentions": {"parse": []}, "flags": 4}
    request(hook + "?wait=true", json.dumps(body).encode())
    time.sleep(1.5)

def main():
    dry = "--dry-run" in sys.argv
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "")
    if not dry and not hook: sys.exit("DISCORD_WEBHOOK_URL is not set")
    first = not os.path.exists(STATE)
    seen = {} if first else json.load(open(STATE))
    ids = candidates()
    for i, pid in enumerate(ids):
        post = get(f"{BASE}/posts/{pid}.json")
        if not (post.get("staff") or post.get("primary_group_name") == "blizzard-tracker"): continue
        text = to_text(post["cooked"])
        digest = hashlib.sha256(text.encode()).hexdigest()
        key = str(pid)
        if seen.get(key) == digest: continue
        # first run: remember everything, post only the newest as a test
        if not first or i == len(ids) - 1:
            title = post.get("topic_title") or post["topic_slug"].replace("-", " ").title()
            link = f"{BASE}/t/{post['topic_slug']}/{post['topic_id']}/{post['post_number']}"
            label = "UPDATED: " if key in seen else ""
            head = f"## {label}{html.unescape(title)}\n{post['username']} | <{link}>\n\n"
            parts = chunks(head + text)
            if len(parts) > MAX_PARTS:
                parts = parts[:MAX_PARTS] + [f"Cut off here. Full post: <{link}>"]
            for part in parts:
                print(part) if dry else send(hook, part)
        seen[key] = digest
        if not dry: json.dump(seen, open(STATE, "w"))
    if not dry: json.dump(seen, open(STATE, "w"))

if __name__ == "__main__":
    main()
