#!/usr/bin/env python3
"""FactVault daily article generator.

Picks the next topic from topics.json, asks Gemini (free tier) to write the
article, checks it, and inserts it into index.html in FactVault's own format.
Uses only the Python standard library. Run by .github/workflows/daily-article.yml (keep this file next to index.html)
"""
import base64, datetime, html, http.client, json, math, os, re, sys, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

_here = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("REPO_ROOT") or (_here if (_here / "index.html").exists() else _here.parent))
INDEX, TOPICS = ROOT / "index.html", ROOT / "topics.json"
API_KEY = os.environ.get("GEMINI_API_KEY", "")
# Tried in order; if one is unavailable or out of quota the next is used.
# Change the list (or set GEMINI_MODELS in the workflow) when Google renames models.
MODELS = [m.strip() for m in os.environ.get(
    "GEMINI_MODELS", "gemini-3.5-flash,gemini-3.1-flash-lite,gemini-2.5-flash").split(",") if m.strip()]
UA = "FactVaultBot/1.0 (https://factvault.github.io)"

CATS = {
    "history":    {"label": "History",    "icon": "📜", "c1": "#2b1d12", "c2": "#8a5a2b"},
    "science":    {"label": "Science",    "icon": "🔬", "c1": "#0f2230", "c2": "#1f6f8b"},
    "theology":   {"label": "Theology",   "icon": "✝️", "c1": "#24162f", "c2": "#6b3fa0"},
    "psychology": {"label": "Psychology", "icon": "🧠", "c1": "#2a1216", "c2": "#c0392b"},
    "mystery":    {"label": "Mystery",    "icon": "❓", "c1": "#0f0e0d", "c2": "#b8860b"},
}
RESERVED = {"home", "history", "science", "theology", "psychology", "mystery", "about", "contact", "comm"}


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- Gemini
def _extract_json(text):
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    return json.loads(text)


def gemini(prompt, temperature=0.7, timeout=90):
    """Ask Gemini for JSON. Slow, busy or failing models are skipped; the next model is tried."""
    if not API_KEY:
        sys.exit("GEMINI_API_KEY is missing. Add it under Settings > Secrets and variables > Actions.")
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }).encode()
    for model in MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            started = time.time()
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": "application/json", "x-goog-api-key": API_KEY})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.load(r)
                parts = data["candidates"][0]["content"]["parts"]
                out = _extract_json("".join(p.get("text", "") for p in parts if not p.get("thought")))
                log(f"[{model}] answered in {time.time() - started:.0f}s")
                return out
            except urllib.error.HTTPError as e:
                log(f"[{model}] HTTP {e.code} after {time.time() - started:.0f}s")
                if e.code in (429, 500, 503) and attempt == 0:
                    time.sleep(30)
                    continue
                break  # try the next model
            except (TimeoutError, OSError, http.client.HTTPException) as e:
                log(f"[{model}] no answer after {time.time() - started:.0f}s ({type(e).__name__}) - trying the next model")
                break  # a slow model is skipped straight away
            except (KeyError, IndexError, json.JSONDecodeError) as e:
                log(f"[{model}] unusable answer: {e!r} (attempt {attempt + 1})")
                time.sleep(5)
    raise RuntimeError("No Gemini model answered in time. Check the model names and your free quota, then run again.")


# ------------------------------------------------------------- Wikipedia
def wiki_summary(title):
    url = "https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_"), safe="")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=30) as r:
            d = json.load(r)
    except Exception:
        return None
    if d.get("type") != "standard" or not d.get("extract"):
        return None
    return {"title": d["title"], "extract": d["extract"][:1200],
            "url": d.get("content_urls", {}).get("desktop", {}).get("page")}


def gather_sources(topic):
    names = gemini(f'List 8 English Wikipedia article titles that best cover this topic: "{topic["title"]}". '
                   f'Notes: {topic.get("notes", "none")}. Answer as JSON: {{"titles": ["..."]}}', 0.3).get("titles", [])
    found = {}
    for n in names:
        s = wiki_summary(str(n))
        if s and s["url"] and s["title"] not in found:
            found[s["title"]] = s
        if len(found) >= 6:
            break
    return found


# --------------------------------------------------------------- writing
PROMPT = """You are the research writer for FactVault, a free, evidence-based blog. Write one article.

TOPIC: {title}
CATEGORY: {cat}
NOTES: {notes}

GROUNDING SOURCES (real Wikipedia pages; base facts on these and on well-established knowledge):
{sources}

RULES
- Tone: calm, clear, honest, balanced. No clickbait, no hype, no preaching. Explain what the evidence shows AND what remains uncertain or disputed. Present religious or contested topics fairly, as a historian would.
- Never invent studies, statistics, dates, names or quotes. If you are not sure of a fact, leave it out.
- Do NOT put any real person's words in quotation marks. The pull_quote must be a summary statement in your own words, credited to a label such as "FactVault Research Desk" or "Scholarly Consensus".
- Do not write URLs. Cite sources only through "wiki_title" values taken EXACTLY from the grounding list.
- Use *italic* and **bold** sparingly. No HTML.
- Length: 1300-2200 words across 5-6 sections. Short paragraphs (2-4 sentences).
{feedback}
Return ONLY JSON in this shape:
{{
 "title": "headline, ideally a question",
 "subtitle": "one line",
 "excerpt": "1-2 sentences for the home page card, under 230 characters",
 "tags": ["two short tag words"],
 "abstract": "3-4 sentence summary",
 "credibility": {{
   "claim": {{"title": "...", "text": "..."}},
   "evidence": {{"title": "...", "text": "..."}},
   "counterpoint": {{"title": "...", "text": "..."}},
   "conclusion": {{"title": "...", "text": "..."}}}},
 "sections": [{{
   "heading": "...",
   "paragraphs": ["..."],
   "findings": ["optional bullet points"],
   "fact_cards": [{{"stat": "a number from the sources OR one emoji", "label": "short label"}}],
   "pull_quote": {{"text": "optional", "cite": "FactVault Research Desk"}},
   "source_titles": ["wiki_title for this section, optional"]}}],
 "conclusion": {{"heading": "What the Evidence Tells Us", "paragraphs": ["..."]}},
 "source_groups": [{{"name": "emoji + group name", "items": [{{"wiki_title": "...", "description": "what this page covers", "type": "short type label"}}]}}]
}}"""


def write_article(topic, sources, feedback=""):
    src_text = "\n".join(f"- {s['title']}: {s['extract']}" for s in sources.values())
    fb = f"\nFIX THESE PROBLEMS FROM YOUR LAST ATTEMPT: {feedback}\n" if feedback else ""
    return gemini(PROMPT.format(title=topic["title"], cat=CATS[topic["category"]]["label"],
                                notes=topic.get("notes", "none"), sources=src_text, feedback=fb), timeout=200)


def _as_list(v):
    return v if isinstance(v, list) else ([] if v in (None, "") else [v])


def canon(title, sources):
    """Match a Wikipedia title Gemini wrote to one we really fetched (ignores 'Wikipedia:' and case)."""
    t = re.sub(r"^wikipedia:\s*", "", str(title or "").strip(), flags=re.I).strip().lower()
    for k in sources:
        if k.lower() == t:
            return k
    return None


def normalize(a):
    """Gemini sometimes sends a plain string where we expect an object or a list. Fix the shape so nothing crashes."""
    if not isinstance(a, dict):
        return {}
    secs = []
    for sec in _as_list(a.get("sections")):
        if not isinstance(sec, dict):
            continue
        sec["paragraphs"] = [str(p) for p in _as_list(sec.get("paragraphs")) if str(p).strip()]
        sec["findings"] = [str(p) for p in _as_list(sec.get("findings")) if str(p).strip()]
        sec["fact_cards"] = [f for f in _as_list(sec.get("fact_cards")) if isinstance(f, dict)]
        pq = sec.get("pull_quote")
        sec["pull_quote"] = pq if isinstance(pq, dict) else ({"text": str(pq), "cite": "FactVault Research Desk"} if pq else {})
        sec["source_titles"] = [str(t) for t in _as_list(sec.get("source_titles"))]
        secs.append(sec)
    a["sections"] = secs
    c = a.get("conclusion")
    if isinstance(c, (str, list)):
        c = {"heading": "What the Evidence Tells Us", "paragraphs": _as_list(c)}
    c = c if isinstance(c, dict) else {}
    c["paragraphs"] = [str(p) for p in _as_list(c.get("paragraphs")) if str(p).strip()]
    a["conclusion"] = c
    cr = a.get("credibility") if isinstance(a.get("credibility"), dict) else {}
    for k in ("claim", "evidence", "counterpoint", "conclusion"):
        if isinstance(cr.get(k), str):
            cr[k] = {"title": k.title(), "text": cr[k]}
    a["credibility"] = cr
    groups = []
    for g in _as_list(a.get("source_groups")):
        if isinstance(g, str):
            g = {"name": "Sources", "items": [g]}
        if not isinstance(g, dict):
            continue
        items = []
        for it in _as_list(g.get("items")):
            if isinstance(it, str):
                it = {"wiki_title": it, "description": it, "type": "Wikipedia"}
            if isinstance(it, dict):
                items.append(it)
        g["items"] = items
        groups.append(g)
    a["source_groups"] = groups
    a["tags"] = [str(t) for t in _as_list(a.get("tags"))]
    return a


def words(a):
    t = " ".join(p for s in a.get("sections", []) for p in s.get("paragraphs", []))
    t += " " + " ".join(p for p in a.get("conclusion", {}).get("paragraphs", []))
    return len(t.split())


def validate(a, sources):
    bad, S = [], lambda v: isinstance(v, str) and v.strip()
    for k in ("title", "subtitle", "excerpt", "abstract"):
        if not S(a.get(k)):
            bad.append(f"missing {k}")
    cred = a.get("credibility", {})
    for k in ("claim", "evidence", "counterpoint", "conclusion"):
        if not (isinstance(cred.get(k), dict) and S(cred[k].get("title")) and S(cred[k].get("text"))):
            bad.append(f"credibility.{k} incomplete")
    secs = a.get("sections", [])
    if len(secs) < 4:
        bad.append("need at least 4 sections")
    if any(not s.get("heading") or len(s.get("paragraphs", [])) < 2 for s in secs):
        bad.append("every section needs a heading and 2+ paragraphs")
    if not a.get("conclusion", {}).get("paragraphs"):
        bad.append("missing conclusion")
    n = words(a)
    if not 900 <= n <= 3500:
        bad.append(f"word count {n} outside 900-3500 (write 1300-2200 words)")
    if len(a.get("excerpt", "")) > 260:
        bad.append("excerpt too long")
    blob = json.dumps(a, ensure_ascii=False)
    if re.search(r"https?://|<[a-zA-Z/]", blob) or re.search(r"lorem ipsum|\bas an ai\b|\[citation", blob, re.I) or "TODO" in blob:
        bad.append("contains URLs, HTML or placeholder text")
    cited = {canon(i.get("wiki_title"), sources) for g in a.get("source_groups", []) for i in g.get("items", [])} - {None}
    if len(cited) < 3:
        bad.append("cite at least 3 wiki_title values exactly as listed in the grounding sources")
    return bad


# ------------------------------------------------------------- rendering
def esc(t):
    t = html.escape(str(t).strip(), quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    return re.sub(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<em>\1</em>", t)


def slugify(t):
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")[:60].strip("-")


def svg_uri(cat, title):
    c = CATS[cat]
    rings = "".join(f'<circle cx="400" cy="180" r="{r}"/>' for r in (70, 120, 170, 230, 300))
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="800" height="360" viewBox="0 0 800 360">'
           f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c["c1"]}"/>'
           f'<stop offset="1" stop-color="{c["c2"]}"/></linearGradient></defs><rect width="800" height="360" fill="url(#g)"/>'
           f'<g fill="none" stroke="#f5f0e8" stroke-opacity=".10">{rings}</g>'
           f'<text x="400" y="215" font-size="110" text-anchor="middle">{c["icon"]}</text>'
           f'<text x="400" y="318" font-family="monospace" font-size="16" letter-spacing="5" fill="#f5f0e8" '
           f'fill-opacity=".65" text-anchor="middle">FACTVAULT · {c["label"].upper()}</text></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


def render(a, cat, slug, sources, date_txt, mins):
    c, uri = CATS[cat], svg_uri(cat, a["title"])
    tags = [str(t) for t in a.get("tags", [])][:2]
    w = a["title"].split()
    h1 = html.escape(a["title"]) if len(w) < 5 else html.escape(" ".join(w[:-3])) + " <em>" + html.escape(" ".join(w[-3:])) + "</em>"

    def pill(t):
        s = sources.get(canon(t, sources))
        return (f'<a class="source-pill" href="{html.escape(s["url"])}" target="_blank" rel="noopener">'
                f'Wikipedia: {html.escape(s["title"])}</a>') if s else ""

    secs = []
    for i, s in enumerate(a["sections"], 1):
        h = [f'    <hr class="section-rule"/>\n    <div class="section">',
             f'      <div class="section-number">Section {i:02d}</div>', f'      <h2>{esc(s["heading"])}</h2>']
        h += [f"      <p>{esc(p)}</p>" for p in s["paragraphs"]]
        if s.get("findings"):
            h.append('      <ul class="findings">' + "".join(f"<li>{esc(f)}</li>" for f in s["findings"]) + "</ul>")
        if s.get("fact_cards"):
            h.append('      <div class="fact-grid">' + "".join(
                f'<div class="fact-card"><div class="stat">{esc(f.get("stat", ""))}</div><div class="label">{esc(f.get("label", ""))}</div></div>'
                for f in s["fact_cards"][:4]) + "</div>")
        pq = s.get("pull_quote") or {}
        if pq.get("text"):
            h.append(f'      <div class="pull-quote"><p>"{esc(pq["text"])}"</p><cite>— {esc(pq.get("cite") or "FactVault Research Desk")}</cite></div>')
        h += [f"      {pill(t)}" for t in s.get("source_titles", []) if canon(t, sources)]
        h.append("    </div>")
        secs.append("\n".join(h))

    cr = a["credibility"]
    steps = "".join(
        f'\n      <div class="cred-step"><span class="cred-icon{cls}">{lab}</span>'
        f'<div class="cred-content"><strong>{esc(cr[k]["title"])}</strong>{esc(cr[k]["text"])}</div></div>'
        for k, lab, cls in (("claim", "Claim", ""), ("evidence", "Evidence", " evidence"),
                            ("counterpoint", "Counterpoint", " counter"), ("conclusion", "Conclusion", " conclusion")))

    n, groups = 0, []
    for g in a.get("source_groups", []):
        items = []
        for it in g.get("items", []):
            s = sources.get(canon(it.get("wiki_title"), sources))
            if not s:
                continue
            n += 1
            items.append(f'        <div class="source-item"><span class="source-num">{n:02d}</span>'
                         f'<a href="{html.escape(s["url"])}" target="_blank" rel="noopener">{esc(it.get("description") or s["title"])}'
                         f'<span class="source-type">{esc(it.get("type") or "Wikipedia")}</span></a></div>')
        if items:
            groups.append(f'      <div class="source-category">\n        <div class="source-category-title">{esc(g.get("name", "Sources"))}</div>\n'
                          + "\n".join(items) + "\n      </div>")

    concl = a["conclusion"]
    page = f'''<div class="page" id="page-{slug}" data-cat="{cat}">
  <div class="hero">
    <div class="hero-category">{c["label"]}{"".join(" · " + html.escape(t) for t in tags)}</div>
    <h1>{h1}</h1>
    <p class="hero-subtitle">{esc(a["subtitle"])}</p>
    <div class="hero-meta">
      <span class="meta-chip"><strong>FactVault</strong> Research Desk</span>
      <span class="meta-dot"></span><span class="meta-chip">{date_txt}</span>
      <span class="meta-dot"></span><span class="meta-chip">{mins} min read</span>
    </div>
  </div>
  <article class="article-body">
    <div class="badge-row">{"".join(f'<span class="badge badge-{cat}">{html.escape(t)}</span>' for t in [c["label"]] + tags)}</div>
    <img class="article-img" src="{uri}" alt="{html.escape(a["title"])}"/>
    <p class="img-caption">Illustration · FactVault Research</p>
    <div class="abstract">
      <div class="abstract-label">Abstract</div>
      <p>{esc(a["abstract"])}</p>
    </div>
    <div class="credibility-block">{steps}
    </div>
{chr(10).join(secs)}
    <div class="conclusion-box">
      <div class="label">Conclusion</div>
      <h2>{esc(concl.get("heading") or "What the Evidence Tells Us")}</h2>
{chr(10).join(f"      <p>{esc(p)}</p>" for p in concl["paragraphs"])}
    </div>
    <div class="sources-section">
      <div class="sources-label">Sources &amp; References</div>
{chr(10).join(groups)}
    </div>
  </article>
</div>'''
    card = f'''<div class="post-card" onclick="showPage('{slug}')">
      <img class="post-card-img" src="{uri}" alt="" loading="lazy"/>
      <div class="post-card-body">
        <div class="post-card-cat">{c["icon"]} {c["label"]}{" · " + html.escape(tags[0]) if tags else ""}</div>
        <div class="post-card-title">{esc(a["title"])}</div>
        <div class="post-card-excerpt">{esc(a["excerpt"])}</div>
        <div class="post-card-meta">{date_txt} · {mins} min read</div>
      </div>
    </div>
'''
    return page, card, n


# ----------------------------------------------------------- site update
def put(text, name, fragment):
    tag = f"<!-- AUTO:{name}:START -->"
    if text.count(tag) != 1:
        sys.exit(f"Marker {tag} must appear exactly once in index.html - was it deleted?")
    i = text.index(tag) + len(tag)
    return text[:i] + "\n" + fragment + text[i:]


STOP = {"the", "a", "an", "of", "to", "and", "in", "on", "is", "are", "do", "does", "did", "why", "how", "what", "who", "was", "were", "we", "you", "it", "for", "with", "about", "really", "actually"}


def _words(t):
    ws = {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.sub(r"[^a-z0-9 ]", " ", t.lower()).split()}
    return ws - STOP


def is_repeat(title, used_titles):
    a = _words(title)
    for u in used_titles:
        b = _words(u)
        if a and b and len(a & b) / min(len(a), len(b)) >= 0.6:
            return True
    return False


def refill(topics, used_titles):
    log("Topic queue empty - asking Gemini for new topics.")
    recent = list(dict.fromkeys(used_titles))[-500:]
    for _ in range(2):
        r = gemini("Suggest 15 new article topics for FactVault, an evidence-based blog on history, science, theology, "
                   "psychology and mysteries. Each must be answerable with real evidence (documented history, published "
                   "research, well-known unresolved questions), non-sensational, and clearly DIFFERENT from every one of "
                   f"these existing titles: {json.dumps(recent, ensure_ascii=False)}. Spread them across categories "
                   f'({", ".join(CATS)}). JSON: {{"topics": [{{"title": "...", "category": "...", "notes": "angle, 1 line"}}]}}', 0.9)
        added = 0
        for t in r.get("topics", []):
            if t.get("category") in CATS and t.get("title") and not is_repeat(t["title"], used_titles):
                topics.append({"title": t["title"], "category": t["category"], "notes": t.get("notes", ""), "done": False})
                used_titles = list(used_titles) + [t["title"]]
                added += 1
        if added:
            return
    sys.exit("Gemini could not suggest any new topics. Add some to topics.json by hand.")


# ------------------------------------------------------ one-time site fixes
# Each fix is safe to run every day: it only changes index.html when the old text is still there.
NEW_SENDMSG = r"""async function sendMsg(nId,eId,mId,fsId) {
  const name=document.getElementById(nId).value.trim();
  const email=document.getElementById(eId).value.trim();
  const message=document.getElementById(mId).value.trim();
  if(!name||!email||!message){alert('Please fill in all fields.');return;}
  if(!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)){alert('Please enter a valid email address.');return;}
  const ok=document.getElementById(fsId);
  const btn=ok.previousElementSibling;
  btn.textContent='Sending...';
  btn.disabled=true;
  try{
    const res=await fetch('https://formspree.io/f/xojbzpwr',{
      method:'POST',
      headers:{'Content-Type':'application/json','Accept':'application/json'},
      body:JSON.stringify({name,email,message})
    });
    if(!res.ok) throw new Error('HTTP '+res.status);
    ok.style.display='block';
    btn.textContent='✓ Sent!';
    [nId,eId,mId].forEach(id=>{document.getElementById(id).value='';});
  }catch(e){
    btn.textContent='Send Message →';
    btn.disabled=false;
    alert('Sorry, your message could not be sent. Please try again in a little while.');
  }
}
"""


def fix_contact_form(site):
    """The old Send button crashed before sending (it looked up a box id that does not exist)."""
    if "document.querySelector('#'+document.querySelector('#'+fsId)" not in site:
        return site
    new, n = re.subn(r"async function sendMsg\(.*?\n\}\n(?=</script>)", lambda m: NEW_SENDMSG, site, count=1, flags=re.S)
    return new if n else site


SITE_FIXES = [("Contact form: Send button now works and reports real errors", fix_contact_form)]


def apply_fixes(site):
    applied = []
    for name, fn in SITE_FIXES:
        new = fn(site)
        if new != site:
            site, _ = new, applied.append(name)
    return site, applied


def main():
    topics = json.loads(TOPICS.read_text(encoding="utf-8"))
    # Scheduled runs are tried more than once a day as a backup; only one article per day.
    # (A run you start by hand always goes ahead.)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and any(
            t.get("published") == datetime.date.today().isoformat() for t in topics):
        log("An article was already written today - nothing to do.")
        return
    site = INDEX.read_text(encoding="utf-8")
    site, fixes = apply_fixes(site)
    used = [t["title"] for t in topics] + re.findall(r'class="post-card-title">([^<]+)<', site)
    if not any(not t.get("done") for t in topics):
        refill(topics, used)
    topic = next((t for t in topics if not t.get("done") and t.get("category") in CATS), None)
    if not topic:
        sys.exit("No usable topics in topics.json.")
    log("Topic:", topic["title"])

    sources = gather_sources(topic)
    if len(sources) < 3:
        sys.exit(f"Only {len(sources)} real Wikipedia sources found for this topic - skipping it.")
    feedback, art = "", None
    for attempt in range(1, 5):
        art = normalize(write_article(topic, sources, feedback))
        try:
            problems = validate(art, sources)
        except Exception as e:  # an odd answer from Gemini must never crash the run
            problems = [f"unexpected structure ({type(e).__name__}) - follow the JSON shape exactly"]
        if not problems:
            break
        feedback = "; ".join(problems)
        log(f"Attempt {attempt} rejected: {feedback}")
        art = None
    if not art:
        sys.exit("Could not produce an article that passes the quality checks. Nothing was changed.")

    slug = slugify(art["title"]) or slugify(topic["title"])
    if slug in RESERVED or f'id="page-{slug}"' in site:
        slug = f"{slug}-{datetime.date.today():%Y%m%d}"
    today = datetime.date.today()
    n_words = words(art)
    mins = max(3, math.ceil(n_words / 220))
    page, card, n_src = render(art, topic["category"], slug, sources, today.strftime("%B %Y"), mins)
    if page.count("<div") != page.count("</div>"):
        sys.exit("Generated page has unbalanced <div> tags - nothing was changed.")

    site = put(site, "PAGES", page + "\n")
    site = put(site, "CARDS", card)
    site = put(site, f"CAT:{topic['category']}", "    " + card)
    INDEX.write_text(site, encoding="utf-8")
    topic.update(done=True, slug=slug, published=today.isoformat())
    TOPICS.write_text(json.dumps(topics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    title = f"New article: {art['title']}"
    Path("/tmp/pr_title.txt").write_text(title, encoding="utf-8")
    fix_lines = "".join(f"- Site fix included: {f}\n" for f in fixes)
    Path("/tmp/pr_body.md").write_text(
        f"**{art['title']}**\n\n{art['excerpt']}\n\n"
        f"- Category: {CATS[topic['category']]['label']}\n- Length: {n_words} words (~{mins} min)\n"
        f"- Wikipedia sources linked: {n_src} (every link was checked to exist)\n"
        f"- Passed automatic checks: structure, length, sources, no URLs/HTML in text\n{fix_lines}\n"
        "**Quick review before you merge:** skim the abstract, the Evidence and Counterpoint boxes, and the pull quote. "
        "Merge to publish, or close this pull request to throw it away (that topic will simply be tried again "
        "on a later run).\n", encoding="utf-8")
    log("Done:", title, "| slug:", slug, "|", n_words, "words |", n_src, "sources")


if __name__ == "__main__":
    main()
