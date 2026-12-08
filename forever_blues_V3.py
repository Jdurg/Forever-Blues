"""Forward Blizzard's WoW: Forever forum posts (US) to a Discord webhook.
Usage: python forever_blues.py [--dry-run]    Needs env DISCORD_WEBHOOK_URL unless dry run."""
import hashlib, html, json, os, re, sys, time, urllib.request
from collections import Counter
from html.parser import HTMLParser

BASE = "https://us.forums.blizzard.com/en/wow"
GROUP = BASE + "/groups/blizzard-tracker/posts.json"
WATCH_TOPICS = [2403040]  # launch hotfix thread; new replies AND edits are caught
STATE = "state.json"
MAX_PARTS = 8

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

def parse(text):
    """Return (section, bullet_parents, line) for every content line."""
    lines = [l.rstrip() for l in text.split("\n") if l.strip()]
    out, section, stack = [], None, []
    for i, line in enumerate(lines):
        bare = line.lstrip()
        if bare.startswith("- "):
            depth = len(line) - len(bare)
            stack = [x for x in stack if x[0] < depth]
            out.append((section, tuple(x[1] for x in stack), line))
            stack.append((depth, line))
        else:
            stack = []
            nxt = lines[i + 1].lstrip() if i + 1 < len(lines) else ""
            if len(bare) <= 60 and nxt.startswith("- "):
                section = bare.strip("*")
                out.append((section, (), None))
            else:
                section = None
                out.append((None, (), line))
    return out

def render(section, parents, line):
    return f"\n**{section}**" if line is None else line

def layout(items, size=1900):
    """Pack lines into messages, breaking between sections or top-level bullets,
    and repeating the headings so no bullet is left orphaned."""
    groups = []
    for it in items:
        sec, parents, line = it
        child = groups and line is not None and parents and groups[-1][-1][0] == sec
        header = groups and len(groups[-1]) == 1 and groups[-1][0][2] is None and groups[-1][0][0] == sec
        if child or header: groups[-1].append(it)
        else: groups.append([it])

    def context(it):
        sec, parents, line = it
        if line is None: return []
        return ([f"**{sec} (cont.)**"] if sec else []) + list(parents)

    out, cur = [], []
    def flush():
        if cur: out.append("\n".join(cur).strip("\n")); cur.clear()
    def length(rows): return sum(len(r) + 1 for r in rows)

    def spaced(g, rows, lead):
        # blank line before each new class under Classes (not before sub-specs)
        first = g[0]
        is_class = (first[0] == "Classes" and not first[1] and first[2]
                    and first[2].startswith("- ") and len(g) > 1)
        if is_class and cur and not lead and cur[-1] != "" and not cur[-1].startswith("\n**"):
            return [""] + rows
        return rows

    for g in groups:
        rows = [render(*it) for it in g]
        lead = context(g[0]) if not cur else []
        rows = spaced(g, rows, lead)
        if length(cur + lead + rows) <= size:
            cur.extend(lead + rows); continue
        if length(context(g[0]) + rows) <= size:
            flush()
            rows = [r for i, r in enumerate(rows) if not (i == 0 and r == "")]
            cur.extend(context(g[0]) + rows) if out else cur.extend(rows)
            continue
        for it, row in zip(g, rows):
            if length(cur + [row]) > size:
                flush(); cur.extend(context(it))
            while length(cur + [row]) > size:
                room = size - length(cur) - 1
                cut = row.rfind(" ", 0, room)
                cut = cut if cut > 0 else room
                cur.append(row[:cut]); row = row[cut:].lstrip(); flush()
            cur.append(row)
    flush()
    return out

def fingerprint(item):
    sec, parents, line = item
    return hashlib.sha256(repr((sec, parents, line)).encode()).hexdigest()[:16]

def changed_items(items, old):
    """Only new or reworded lines, with their headings and parent bullets."""
    left, keep = Counter(old), set()
    for i, it in enumerate(items):
        f = fingerprint(it)
        if left[f] > 0: left[f] -= 1; continue
        if it[2] is None: continue
        keep.add(i)
        for j in range(i):
            s, _, line = items[j]
            if s == it[0] and (line is None or line in it[1]):
                if line is None or items[j][1] == it[1][:len(items[j][1])]: keep.add(j)
    return [items[i] for i in sorted(keep)]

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

def send(hook, content, role=""):
    mentions = {"parse": [], "roles": [role]} if role else {"parse": []}
    if role: content = f"<@&{role}>\n{content}"
    body = {"content": content, "allowed_mentions": mentions, "flags": 4}
    request(hook + "?wait=true", json.dumps(body).encode())
    time.sleep(1.5)

def title_for(post):
    try:
        return get(f"{BASE}/t/{post['topic_id']}.json")["title"]
    except Exception:
        return post["topic_slug"].replace("-", " ").title()

def main():
    dry = "--dry-run" in sys.argv
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "")
    role = os.environ.get("UPDATES_ROLE_ID", "").strip()
    if not dry and not hook: sys.exit("DISCORD_WEBHOOK_URL is not set")
    first = not os.path.exists(STATE)
    seen = {} if first else json.load(open(STATE))
    def save():
        if not dry: json.dump(seen, open(STATE, "w"))
    ids = candidates()
    for i, pid in enumerate(ids):
        post = get(f"{BASE}/posts/{pid}.json")
        if not (post.get("staff") or post.get("primary_group_name") == "blizzard-tracker"): continue
        text = to_text(post["cooked"])
        digest = hashlib.sha256(text.encode()).hexdigest()
        key, lkey = str(pid), f"lines:{pid}"
        items = parse(text)
        prints = [fingerprint(x) for x in items]
        if seen.get(key) == digest:
            seen[lkey] = prints  # backfill posts sent by the older version
            continue
        if not first or i == len(ids) - 1:
            edited = key in seen
            body = items
            if edited and lkey in seen: body = changed_items(items, seen[lkey])
            link = f"{BASE}/t/{post['topic_slug']}/{post['topic_id']}/{post['post_number']}"
            label = ("CHANGED LINES: " if lkey in seen else "UPDATED: ") if edited else ""
            head = f"## {label}{html.unescape(title_for(post))}\n{post['username']} | <{link}>"
            if not body:
                body = [(None, (), "Blizzard edited this post without adding new lines. See the link.")]
            parts = layout([(None, (), head)] + body, 1850)
            if len(parts) > MAX_PARTS:
                parts = parts[:MAX_PARTS] + [f"Cut off here. Full post: <{link}>"]
            for n, part in enumerate(parts):
                if dry: print(part, "\n-----")
                else: send(hook, part, role if n == 0 and not edited else "")
        seen[key], seen[lkey] = digest, prints
        save()
    save()

if __name__ == "__main__":
    main()
