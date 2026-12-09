"""Search over conversations: free keyword matching, then optional AI ranking."""

import collections
import concurrent.futures
import functools
import glob
import json
import math
import os
import re
import sys
import time
from itertools import zip_longest

from tetherlib.core import AGENTS, TetherError, UUID_RE, ago, parse_opts

from tetherlib import ai, backups, core, herdr, store, usage


STOPWORDS = frozenset(
    "a an and are as at be been by do does did for from had has have how i if in is it its me my of on or "
    "so that the their there this to was we were what when where which who why will with would you your "
    "about find found look looking talked discussed conversation session chat remember remembered thing "
    "things stuff something somewhere".split())

SEARCH_SCOPES = ("open", "closed", "deleted")

SHORT_TERM = 3    # a search term of up to this many characters matches only as a whole word

DIGEST_TOP = 12   # candidates the ranking step sees

DEEP_TOP = 3      # conversations a deep read covers

DEEP_CAP = 60000  # characters of one conversation sent in a deep read


def transcript_file(agent, session, home=None):
    """The one file that holds a session's conversation (under the agent's home, or a backup laid out the same)."""
    if not UUID_RE.match(session or ""):
        return None
    if agent == "claude":
        hits = glob.glob(os.path.join(home or store._claude_home(), "projects", "*", session + ".jsonl"))
        return hits[0] if hits else None
    path = os.path.join(home or store._copilot_home(), "session-state", session, "events.jsonl")
    return path if os.path.isfile(path) else None


def readable_turns(agent, path):
    """[(role, text)] in order: what the user and the assistant said. No tool output, attachments or
    system reminders."""
    turns = []
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                t = e.get("type")
                if agent == "claude":
                    if t not in ("user", "assistant") or e.get("isMeta"):
                        continue
                    c = (e.get("message") or {}).get("content")
                    if isinstance(c, list):
                        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
                    role = t
                else:
                    if t not in ("user.message", "assistant.message"):
                        continue
                    c = (e.get("data") or {}).get("content")
                    role = "user" if t == "user.message" else "assistant"
                c = (c or "").strip() if isinstance(c, str) else ""
                if c and not c.startswith(("<", "Caveat:")):
                    turns.append((role, c))
    except OSError:
        pass
    return turns


def search_corpus(scopes):
    """The conversations to search: [{space_id, space, state, agent, session, tab, last_used, path,
    via_backup}]. open / closed: the sessions of linked spaces, from the agent's own copy or, if the agent
    has swept it, from the backup. deleted: the backup of spaces tether no longer links. A session is
    searched once (a backup of a session of a live space is just another copy of it)."""
    try:
        live = {sp["id"]: sp for sp in herdr.herdr_ls()}
    except TetherError:
        live = None
    with store.State() as st:
        data = {k: v for k, v in st.data.items() if v.get("terminals") or v.get("agents")}
    docs, seen = [], set()

    def add(sid, name, state, e):
        agent = e.get("agent")
        if agent not in AGENTS or not UUID_RE.match(e.get("session") or ""):
            return
        src = backups.source_session(e)
        if (agent, src) in seen:
            return
        path = transcript_file(agent, src)
        via_backup = False
        if not path:
            path = transcript_file(agent, src, os.path.join(backups.backup_dir(), agent))
            via_backup = bool(path)
        if not path:
            return
        seen.add((agent, src))
        docs.append({"space_id": sid, "space": name or sid, "state": state, "agent": agent, "session": e["session"],
                     "src": src, "tab": e.get("tab_name") or "", "last_used": e.get("last_used") or "",
                     "path": path, "via_backup": via_backup, "cwd": e.get("cwd") or "",
                     "continued_from": (e.get("continued_from") or {}).get("session") or ""})
        # the parts of this session before Claude compacted it are separate files: searched too, as "earlier part" of the same space
        for part in backups.earlier_sessions(agent, src):
            if (agent, part) in seen:
                continue
            part_path = transcript_file(agent, part)
            part_backup = False
            if not part_path:
                part_path, part_backup = transcript_file(agent, part, os.path.join(backups.backup_dir(), agent)), True
            if part_path:
                seen.add((agent, part))
                docs.append({"space_id": sid, "space": name or sid, "state": state, "agent": agent, "session": part, "src": part,
                             "tab": ((e.get("tab_name") or "") + " · earlier part").lstrip(" ·"), "last_used": e.get("last_used") or "",
                             "path": part_path, "via_backup": part_backup, "cwd": e.get("cwd") or "", "continued_from": ""})

    for sid, sp, _addr, e in store.all_links(data):
        state = "open" if live is not None and sid in live else "closed"
        if state in scopes:
            add(sid, (live[sid].get("name") if state == "open" else None) or sp.get("name"), state, e)
    if "deleted" in scopes:
        for r in backups.deleted_spaces():
            for l in r["links"]:
                add(r["id"], r["name"], "deleted", dict(l, last_used=r["backed_up"]))
    return docs


def query_terms(query):
    # "Acme's" is Acme, not Acme and "s": a possessive is dropped, and so is any one-letter leftover, because a
    # term of one letter matches inside nearly every word and drowns the words that were meant.
    text = re.sub(r"['’]s\b", "", query.lower())
    words = re.findall(r"[a-z0-9][a-z0-9_.\-/]*[a-z0-9]|[a-z0-9]", text)
    return list(dict.fromkeys([w for w in words if w not in STOPWORDS and len(w) > 1] or words))


@functools.lru_cache(maxsize=256)
def _term_re(term):
    """How a search term is found in lower-case text. A longer term matches inside words ("investig" finds
    "investigation"); one of up to three characters ("us", "api") only as a whole word, or "us" would match
    "status" and "business". The web mod highlights with the same rule (pieces() in tether-search)."""
    body = re.escape(term)
    return re.compile(body if len(term) > SHORT_TERM else rf"(?<![a-z0-9]){body}(?![a-z0-9])")


def _snippet(text, terms, width=260):
    low = text.lower()
    hits = [m.start() for m in (_term_re(t).search(low) for t in terms) if m]
    i = min(hits) if hits else 0
    start = max(0, i - 90)
    return ("…" if start else "") + " ".join(text[start:start + width].split()) + ("…" if start + width < len(text) else "")


BM25_K1, BM25_B = 1.2, 0.75
COPY_OVERLAP = 0.6  # share of typed messages two conversations must have in common to count as copies (real copies: 0.6 to 0.96; forks that diverged: under 0.2)


def _saturate(tf, length, avg_length):
    """A term's weight from how often it occurs, with two limits: it levels off (the tenth mention adds little) and it is judged against the
    conversation's length, so a long conversation does not win just by being long (a standard BM25 term)."""
    return (BM25_K1 + 1) * tf / (tf + BM25_K1 * (1 - BM25_B + BM25_B * length / avg_length))


def _said(turns):
    """The longer things the person typed, normalised: what two copies of one conversation have in common."""
    return {" ".join(t.split()).lower() for role, t in turns if role == "user" and not core.carried_kind(t) and len(t) >= 40}


def group_copies(rows):
    """A fork, or a copy made by Continue, repeats an earlier conversation: it records where it came from, or it shares what was typed. List
    each such family once, as its best-scoring member, with the others under "also" (space, tab, agent), so copies do not take the places of
    different conversations. rows are best first."""
    parent = list(range(len(rows)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        parent[max(find(a), find(b))] = min(find(a), find(b))  # the better-scoring row (the lower index) stays the head

    by_session = {}
    for i, r in enumerate(rows):
        by_session[r["session"]] = by_session[r.get("src") or r["session"]] = i
    said = [_said(r["_turns"]) for r in rows]
    for i, r in enumerate(rows):
        if r.get("continued_from") in by_session:
            union(i, by_session[r["continued_from"]])
        for k in range(i):  # copies share most of what was typed (a fork that has since gone its own way does not: that is a different conversation)
            both = len(said[i] & said[k])
            if both >= 2 and both >= COPY_OVERLAP * len(said[i] | said[k]):
                union(i, k)
    heads, out = {}, []
    for i, r in enumerate(rows):
        h = find(i)
        if h == i:
            heads[i] = r
            out.append(r)
        else:
            heads[h].setdefault("also", []).append({"space": r["space"], "tab": r["tab"], "agent": r["agent"], "state": r["state"],
                                                    "session": r["session"]})
    return out


def lexical_rank(terms, docs, limit=15):
    """Tier 1. Rows for the conversations that match, best first. A term counts as a substring (so
    "investig" finds "investigation"), rarer terms weigh more, words the user typed count extra, and
    the whole query or two terms in a row as a phrase count more. score is 0..100."""
    n = len(docs)
    scored = []
    df = collections.Counter()
    for d in docs:
        turns = readable_turns(d["agent"], d["path"])
        low = [(role, t.lower()) for role, t in turns]
        # Claude's summary of the session so far, and tether's "older messages left out" note, are the first "user" message of many long
        # sessions. They are not what the person typed and they recap everything, so they must not count as typed words or as the main text.
        carried = [core.carried_kind(t) is not None for _, t in turns]
        tf = {w: sum(len(_term_re(w).findall(x)) for (_, x), c in zip(low, carried) if not c) for w in terms}
        tfc = {w: sum(len(_term_re(w).findall(x)) for (_, x), c in zip(low, carried) if c) for w in terms}
        tfu = {w: sum(len(_term_re(w).findall(x)) for (role, x), c in zip(low, carried) if role == "user" and not c) for w in terms}
        for w in terms:
            if tf[w] or tfc[w]:
                df[w] += 1
        length = sum(len(t) for (_, t), c in zip(turns, carried) if not c) or 1
        scored.append((d, turns, low, tf, tfu, tfc, carried, length))
    avg_length = sum(s[-1] for s in scored) / len(scored) if scored else 1
    rows = []
    phrase = " ".join(terms)
    pairs = [" ".join(terms[i:i + 2]) for i in range(len(terms) - 1)]
    for d, turns, low, tf, tfu, tfc, carried, length in scored:
        idf = {w: math.log(1 + n / (1 + df[w])) for w in terms}
        score = sum(idf[w] * _saturate(tf[w], length, avg_length) for w in terms if tf[w])
        score += sum(0.4 * idf[w] for w in terms if not tf[w] and tfc[w])  # only in the recap: a weak hint, not a match
        score += sum(0.5 * idf[w] * _saturate(tfu[w], length, avg_length) for w in terms if tfu[w])
        joined = "\n".join(x for (_, x), c in zip(low, carried) if not c)
        if len(terms) > 1 and phrase in joined:
            score += 2 * sum(idf.values())
        score += sum(0.5 * sum(idf[w] for w in p.split()) for p in pairs if p in joined)
        if score <= 0:
            continue
        # A conversation with all the words ranks above one with a few of them, however often they come up there.
        score *= sum(1 for w in terms if tf[w] or tfc[w]) / len(terms)
        ranked_turns = sorted(range(len(low)), key=lambda i: (carried[i], -sum(1 for w in terms if _term_re(w).search(low[i][1]))))
        snippets = [{"role": turns[i][0], "text": _snippet(turns[i][1], terms)}
                    for i in ranked_turns[:3] if any(_term_re(w).search(low[i][1]) for w in terms)]
        rows.append(dict(d, score=score, snippets=snippets, chars=sum(len(t) for _, t in turns), _turns=turns))
    rows.sort(key=lambda r: -r["score"])
    rows = group_copies(rows)
    top = rows[0]["score"] if rows else 1
    for r in rows[:limit]:
        r["score"] = round(100 * r["score"] / top)
        r["title"] = backups.session_title(r["agent"], r["src"])
    return rows[:limit]


def recent_rows(docs, limit=DIGEST_TOP):
    """Candidates when no keyword matched: the most recently used conversations, for the AI step to judge."""
    rows = []
    for d in sorted(docs, key=lambda d: d["last_used"], reverse=True)[:limit]:
        turns = readable_turns(d["agent"], d["path"])
        rows.append(dict(d, score=0, snippets=[], chars=sum(len(t) for _, t in turns), _turns=turns,
                         title=backups.session_title(d["agent"], d["src"])))
    return rows


def _digest(i, r):
    turns = r.get("_turns") or readable_turns(r["agent"], r["path"])
    users = [t for role, t in turns if role == "user" and not core.carried_kind(t)]
    recap = next((core.compaction_gist(t) for role, t in turns if role == "user" and core.carried_kind(t) == "compaction"), "")
    firsts, lasts = users[:2], [u for u in users[-2:] if u not in users[:2]]
    lines = [f"[{i}] space: {r['space']}  tab: {r['tab'] or '-'}  ({r['state']}, {r['agent']}, last used {r['last_used'][:10] or '?'})"]
    if recap:  # a long session that was compacted: what it was about, since the first thing typed may be long gone
        lines.append(f"    about: {backups._clean(recap, 200)}")
    lines.append("    first asked: " + " | ".join(backups._clean(u, 200) for u in firsts))
    if lasts:
        lines.append("    last asked: " + " | ".join(backups._clean(u, 200) for u in lasts))
    for sn in r["snippets"]:
        lines.append(f"    matched ({sn['role']}): {sn['text']}")
    return "\n".join(lines)


def search_estimate(rows, corpus, model):
    """What the AI steps would cost, in tokens (about 4 characters each), for these results."""
    digests = sum(len(_digest(i, r)) for i, r in enumerate(rows[:DIGEST_TOP], 1))
    deep = sum(min(r["chars"], DEEP_CAP) for r in rows[:DEEP_TOP])
    return {"corpus_sessions": corpus, "rank_candidates": min(len(rows), DIGEST_TOP), "rank_tokens": digests // 4 + 500,
            "deep_sessions": min(len(rows), DEEP_TOP), "deep_tokens": deep // 4 + 400 * min(len(rows), DEEP_TOP),
            "model": model}


def expand_with_ai(query, terms):
    """Widen a description into related words, so the ranking step can see conversations that say it differently (a moving image: an
    animation). One small, cheap call that sends only the search text. -> (new words, cost); ([], None) if the call fails: the search then
    goes on with the words as typed."""
    prompt = ("A person is trying to find an old conversation by describing it. Reply with ONLY a JSON array of up to 12 lowercase single words "
              "that would likely appear in that conversation if the description is right: synonyms, related terms and other ways of saying it "
              "(for 'moving image': animation, animated, motion, gif, video, transition). Do not repeat the words of the description.\n\n"
              f"Description: {query}")
    try:
        text, cost = ai.ask_ai(prompt, "haiku", budget=0.1, agent="claude")
        raw = ai.parse_json_answer(text)
    except TetherError:
        return [], None
    words = []
    for w in raw if isinstance(raw, list) else []:
        w = str(w).strip().lower()
        if re.fullmatch(r"[a-z][a-z0-9-]{2,24}", w) and w not in terms and w not in words and w not in STOPWORDS:
            words.append(w)
    return words[:12], cost


def merge_candidates(by_words, by_related):
    """The ranking step's candidates: the best of each list in turn (what the words matched, what the related words matched), without repeats."""
    out, seen = [], set()
    for pair in zip_longest(by_words[:DIGEST_TOP], by_related[:DIGEST_TOP]):
        for r in pair:
            if r is not None and (r["agent"], r["session"]) not in seen:
                seen.add((r["agent"], r["session"]))
                out.append(r)
    return out + [r for r in by_words[DIGEST_TOP:] if (r["agent"], r["session"]) not in seen]


def rank_with_ai(query, rows, model):
    """Tier 2: re-rank the top candidates from their digests. -> (rows, cost)"""
    cands = rows[:DIGEST_TOP]
    prompt = (f"You rank past conversations for a search. The user is looking for:\n  {query}\n\n"
              f"Below are {len(cands)} candidate conversations (digests only). Judge which one the user most likely means. "
              'Reply with ONLY a JSON array, best first: [{"id": <number>, "score": <0-100>, "why": "<one short sentence>"}]. '
              "Give a low score (0-10) to ones that clearly do not match. Use only the digests.\n\n"
              + "\n\n".join(_digest(i, r) for i, r in enumerate(cands, 1)))
    text, cost = ai.ask_claude(prompt, model)
    answer = ai.parse_json_answer(text)
    by_id = {}
    for a in answer if isinstance(answer, list) else []:
        try:
            by_id[int(a["id"])] = a
        except (KeyError, TypeError, ValueError):
            continue
    for i, r in enumerate(cands, 1):
        a = by_id.get(i)
        r["keyword_score"] = r["score"]
        r["score"] = max(0, min(100, int(a.get("score", 0)))) if a else 0
        r["why"] = str(a.get("why", ""))[:300] if a else ""
    cands.sort(key=lambda r: -r["score"])
    return cands + rows[DIGEST_TOP:], cost


def deep_read(query, rows, model):
    """Tier 3: the full text of each given row, one Claude call each, in parallel. -> (rows, cost)"""
    def one(r):
        turns = r.get("_turns") or readable_turns(r["agent"], r["path"])
        text = "\n".join(f"{role.upper()}: {t}" for role, t in turns)
        if len(text) > DEEP_CAP:
            text = text[:DEEP_CAP // 2] + "\n[... middle left out ...]\n" + text[-DEEP_CAP // 2:]
        prompt = (f"The user is looking for a past conversation:\n  {query}\n\nHere is one conversation (what was said; "
                  'tool output left out). Does it match? Reply with ONLY JSON: {"score": <0-100>, "why": "<one short sentence>", '
                  '"quote": "<a short verbatim passage from it that matches, or empty>"}\n\n' + text)
        out, cost = ai.ask_claude(prompt, model)
        return r, ai.parse_json_answer(out), cost
    total, done = 0.0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=DEEP_TOP) as pool:
        for r, a, cost in pool.map(one, rows):
            r["keyword_score"] = r.get("keyword_score", r["score"])
            r["score"] = max(0, min(100, int(a.get("score", 0)))) if isinstance(a, dict) else 0
            r["why"] = str(a.get("why", ""))[:300] if isinstance(a, dict) else ""
            r["quote"] = str(a.get("quote", ""))[:300] if isinstance(a, dict) else ""
            total += cost or 0
            done.append(r)
    done.sort(key=lambda r: -r["score"])
    return done, total


def search_cmd(args):
    flags, vals, words = parse_opts(args, flags=("--rank", "--deep", "--json"), valued=("--scope", "--limit", "--sessions"))
    query = " ".join(words).strip()
    if not query:
        sys.exit("usage: tether search <words or a question> [--scope open,closed,deleted] [--rank] [--deep] [--json]")
    scopes = [x for x in (vals.get("--scope") or "open,closed").split(",") if x]
    bad = [x for x in scopes if x not in SEARCH_SCOPES]
    if bad or not scopes:
        sys.exit(f"tether: --scope takes {', '.join(SEARCH_SCOPES)} (comma separated), not {bad or 'nothing'}")
    try:
        limit = int(vals.get("--limit") or 15)
    except ValueError:
        sys.exit("tether: --limit takes a number")
    model, cost, tier, t0 = ai.search_model(), None, 1, time.time()
    docs = search_corpus(scopes)
    terms = query_terms(query)
    rows = lexical_rank(terms, docs, limit)
    expanded = []
    if "--rank" in flags or "--deep" in flags:
        # the ranking step only sees what the words found, so first widen the description into related words
        expanded, cost = expand_with_ai(query, terms)
        if expanded:
            rows = merge_candidates(rows, lexical_rank(expanded, docs, DIGEST_TOP))
    fallback = False
    estimate = search_estimate(rows if rows else recent_rows(docs), len(docs), model)
    estimate["no_keyword_match"] = not rows
    if not rows and ("--rank" in flags or "--deep" in flags):
        rows, fallback = recent_rows(docs), True  # nothing matched the words: let the AI judge the recent ones
    wanted = [x for x in (vals.get("--sessions") or "").split(",") if x]
    if "--rank" in flags and rows:
        rows, rank_cost = rank_with_ai(query, rows, model)
        cost = (cost or 0) + (rank_cost or 0)
        tier = 2
    if "--deep" in flags and rows:
        targets = [r for r in rows if r["session"] in wanted or r["src"] in wanted] if wanted else rows[:DEEP_TOP]
        if targets:
            deep, c = deep_read(query, targets, model)
            cost = (cost or 0) + c
            rest = [r for r in rows if r not in targets]
            rows, tier = sorted(deep + rest, key=lambda r: (r in rest, -r["score"])), 3
    out = [{k: v for k, v in r.items() if not k.startswith("_") and k not in ("path", "chars")} for r in rows]
    usage.record("search", mode="deep" if "--deep" in flags else "rank" if "--rank" in flags else "words", results=len(out), corpus=len(docs),
                  fallback=fallback, expanded=len(expanded), seconds=usage.since(t0), cost=cost)
    if "--json" in flags:
        print(json.dumps({"query": query, "terms": terms, "expanded": expanded, "scopes": scopes, "tier": tier, "model": model, "cost_usd": cost,
                          "corpus": len(docs), "estimate": estimate, "fallback": fallback, "results": out}))
        return
    if not out:
        print(f"no keyword match in {len(docs)} conversation(s) of {', '.join(scopes)} spaces"
              + (f"; --rank would look at your {estimate['rank_candidates']} most recent ones (about {estimate['rank_tokens']:,} tokens)"
                 if docs else ""))
        return
    for r in out:
        print(f"{r['score']:>3}  {r['space']} / {r['tab'] or '-'}  [{r['state']}, {r['agent']}]  {ago(r['last_used']) if r['last_used'] else ''}")
        print(f"     {r['title'] or '(no first message found)'}")
        if r.get("also"):
            print("     also: " + ", ".join(a["space"] + (f" · {a['tab']}" if a["tab"] and not a["tab"].isdigit() else "") for a in r["also"]))
        if r.get("why"):
            print(f"     why: {r['why']}")
        if r.get("quote"):
            print(f"     “{r['quote']}”")
        elif r["snippets"]:
            print(f"     {r['snippets'][0]['role']}: {r['snippets'][0]['text']}")
    print(f"{len(out)} of {len(docs)} conversation(s)"
          + (f"; AI cost ${cost:.3f}" if cost else f"; --rank would use about {estimate['rank_tokens']:,} tokens, "
             f"--deep about {estimate['deep_tokens']:,} ({model})"))
