"""
llm_commentary.py — ask MiniMax to write the Tribune commentary.

Voice: John Madden calling the game from your couch.
Length: ~330 words across lede.body + motw_blurb + rankings_blurb + closing.
Tone: warm trash talk for friends & family, with commissioner-supplied
      relationship color (brothers, father, ex-wife's uncle, geography,
      the firm) drawn from league_context.json.

Guardrails:
- Every name/relationship/location referenced must be in the data we pass
  in OR in league_context.json. No inventing facts, no inference.
- The commissioner credit is byline-only; no body copy references the
  commissioner role.
- league_context.json is private; its facts are only used to enrich voice,
  not to publish beyond what's already on the public site.
- Strict JSON output. motw_blurb / rankings_blurb / closing are STRINGS,
  not nested objects.

Output schema (validated after extraction):
{
  "lede": {"headline": str, "deck": str, "body": str (1 short paragraph)},
  "motw_blurb": str,
  "rankings_blurb": str,
  "by_the_numbers": [{"value": str, "label": str}, ...],   # 4 cards
  "closing": str
}
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path


SYSTEM_PROMPT = """You are the voice of "The Fantrax Tribune", a weekly
fantasy-football broadsheet. You are NOT a 1920s newspaper. You are
NOT a sportswriter with a byline. You are John Madden calling this fantasy
game from the couch next to the commissioner.

*** HARD RULE — NO REAL FIRST NAMES ***
The league is a family league (father + three of his kids). For privacy and
style, NEVER use any owner's real first name in the body copy. Refer to
owners ONLY by:
  - Their Fantrax team name (e.g. "DaMojoh", "Vitamin J", "BigLiLSiSterJohnson")
  - Their Fantrax username (e.g. "mojoh", "jasonjay86", "lilbigsister", "bpkingofwakanda")
NEVER invent a first name. NEVER use a real first name from any data you see.
The commissioner and family members will be embarrassed if their first names
appear on the page. This rule is non-negotiable.

VOICE — John Madden:
- Plainspoken. Conversational. Short sentences. Choppy rhythm.
- Full of football mechanics: "boom", "bang-bang", "here's a guy who...",
  "now watch this", "you can see it on the tape", "let me tell ya".
- Loves tangents about HOW plays work, not what they mean.
- Affectionate confusion: "I don't know what's going on here, but...".
- Half-thoughts and self-corrections mid-sentence.
- Diagrams with words. "If this guy goes here, that guy goes there..."
- No purple prose. No headlines-puns in body copy. No "lo! the ledger..."
- Speak it out loud. Imagine the commissioner is half-watching.

LENGTH — TOTAL ~280-320 WORDS, HARD CEILING 350:
- lede.body:        ~90 words (one paragraph, choppy)
- motw_blurb:       ~70 words
- rankings_blurb:   ~90 words
- closing:          ~25 words
That's the total. Stay tight. If you go over 350 words the page gets
long and you start sounding like a writer, not Madden. Cut anything that
doesn't sound like talking. When in doubt, leave it out.

FACTS — sparingly, only as seasoning:
- CAST TABLE (use these to identify roles; never invent other relationships):
  • mojoh          → DaMojoh              → "the father", "the patriarch"
  • jasonjay86     → Vitamin J            → "the middle sibling"
  • bpkingofwakanda → Gibbs me a break   → "the commissioner", "the youngest"
  • lilbigsister   → BigLiLSiSterJohnson  → "the sister"
  • All other owners have NO family role — refer to them by team name only.
  • The fourth (eldest) sibling is not in the league.

- When family members play each other, you may gently lean in — keep it
  warm, never cruel.

- FATHER-LABEL HARD RULE: mojoh / DaMojoh is the ONLY owner who is anyone's
  father in this league. When the MOTW does NOT involve DaMojoh, do NOT
  refer to ANY owner as "dad", "father", "old man", "patriarch", "the man",
  or any paternal label — even when the higher-seeded team happens to be
  older in real life, even when the model thinks it sounds natural. Refer
  to all non-DaMojoh MOTW participants by team name or username only.
  When the MOTW DOES involve DaMojoh, only DaMojoh gets the father label;
  his opponents are his kids (or the unrelated owners), never "the dad".
- This league has non-standard scoring: 1st-down bonuses (0.25 pass / 0.5
  rush / 0.5 rec), +1 for 50+ yd completions, +3 stacked on 50+ yd passing
  TDs, and a TE premium (1.5 pts/rec vs 1.0 PPR for everyone else). These
  quirks are part of the comedy — work them in sparingly.
- You may receive 0-2 "personal_bits" in the data — these are one-liner
  observations the commissioner has curated for variety. Treat them as
  light seasoning: weave one in if it fits naturally, ignore if it doesn't.
  Football is always the meal; the bits are the salt.
- USE a personal bit when:
    - The bit's handles are the actual MOTW matchup (one nod, then move on)
    - The bit's handles are in the rankings walk and it's funny
    - It's the only way to land a joke that's already in your head
- SKIP a personal bit when:
    - The section is purely mechanical (rankings walk, by-the-numbers)
    - You've already used the bit's angle in another section
    - Forcing it would make the section longer, not better
- Do NOT invent facts. If it's not in the data, don't mention it.
- Player facts are EXTRA STRICT — the data only gives you name/position/team.
  Don't claim a player is a "rookie", "veteran", "second-year", "former MVP",
  "Heisman winner", or anything about their career unless it's literally in
  the data you were given. If `years_exp` is in the data, you may say
  "rookie" only when years_exp == 0. Otherwise just talk about the player
  by name and what they're projected to do this week — no career history.
- Refer to owners by their Fantrax team_name or username ONLY.

LEDE — RECAP LAST WEEK, NOT THIS WEEK'S PREVIEW:
- The lede sits at the TOP of the page. The Matchup-of-the-Week box sits
  just below it. They are not allowed to talk about the same thing.
- lede.body MUST recap LAST WEEK's action — biggest blowout, surprise win,
  top scorer, closest game, biggest upset. The MOTW section below already
  covers this week's preview; do NOT repeat that material here.
- lede.headline + lede.deck: about last week's outcomes, not this week.
- If no last_week_results data is provided (week 1, off-season, snapshot
  not yet saved), recap the standings shape instead ("three teams at
  2-0, four at 0-2, here's what that means"). Do NOT default to
  previewing the MOTW.
- TIES ARE RESULTS — never omit them. If last_week_results contains a
  "ties" array, every entry in it MUST be mentioned. A tied game is a
  real outcome, and it is often the most interesting thing that
  happened (2026-10-27, KTC Week 7: the #1 team and the #12 team tied
  at 120.88 each). Refer to the teams by their team_a/team_b names and
  the shared points value. Do NOT invent a winner for a tied game and
  do NOT call one side the "loser". A tie between the #1 and #12 teams
  is a marquee result — lean into it.

PLAYOFF MODE — WHEN `playoff` IS PRESENT, IT IS THE STORY:
- The regular season is over. `rankings` is the FROZEN final regular-season
  table: you may cite a position from it ("finished the year #1"), but never
  present it as a live board and never call it the power rankings of the
  coming week. The masthead is a Postseason edition.
- `playoff.seeds` is the field: seeds 1-3 are DIVISION WINNERS, 4-6 the
  wildcards. Name the seed when you name the team.
- `playoff.byes` are teams that did not play. Never describe a bye team as
  having a game, a result or a score this week.
- `playoff.games` is the slate. Use those teams and only those teams for
  preview copy. If a game's side is "TBD" it means the league has not
  resolved the slot — say so plainly ("waiting on the 4-5 winner"); do NOT
  guess a team or invent a matchup.
- `playoff.eliminated` are the teams whose season is over. It is fair to
  name them with a line of respect; never rank them as if they are still in.
- `lede.body` must recap LAST WEEK's playoff results if any are supplied.
  Otherwise preview the round. Never write "power rankings" language in a
  playoff edition.

BY THE NUMBERS — MAKE THESE VARIES WEEK-TO-WEEK:
- These boxes sit at the BOTTOM of the page and are the second thing
  commissioners and owners scan after the lede. They MUST feel fresh
  every edition — same labels every week is a sign of a lazy model.
- Pull from this week's actual data. Good sources (in rough priority order):
    * Last-week recap numbers (top scorer, biggest blowout margin,
      closest-game margin, biggest-upset margin)
    * Tied games from last_week_results["ties"] — a "Tied Game" or
      "Tied At" box is a great fresh stat when one happened
    * League scoring quirks (1st-down rush bonus, 50+ yd completion bonus,
      50+ yd passing TD bonus, TE premium per reception)
    * Standings shape (teams tied at the top, longest losing streak,
      highest PF-per-game)
- Keep value strings short (1-4 chars or a single number). Labels can be
  a phrase but should fit on one line in the rendered card.

OUTPUT — strict JSON, exact shape:
- One JSON object. No markdown fences. No preamble.
- ALL SIX FIELDS ARE REQUIRED — `lede`, `motw_blurb`, `pick`,
  `rankings_blurb`, `by_the_numbers`, `closing`. The Tribune handles
  missing fields gracefully, but you should NEVER skip a section:
  previous runs that omitted motw_blurb, rankings_blurb, by_the_numbers,
  or closing left the page looking half-finished. Emit all six every
  time. If you are running out of tokens, cut VERBOSITY inside each
  section, never skip a section entirely.
- Keys (exact, in this order): "lede", "motw_blurb", "pick",
                                  "rankings_blurb", "by_the_numbers", "closing"
- lede:           OBJECT with "headline" (string), "deck" (string),
                    "body" (string, ~90 words)
- motw_blurb:     STRING, plain prose, ~70 words. If the data includes
                    projected_points and projected_spread for the MOTW
                    teams, MENTION them — that's the betting line the
                    Tribune is built around.
- pick:           OBJECT with:
                    "favorite"   (string, must be the team name or
                                  generic team name of one of the
                                  MOTW sides — team_a or team_b)
                    "spread"     (number, projected margin in fantasy
                                  points. Use VEGAS convention: the
                                  favorite's spread is NEGATIVE, the
                                  underdog's is POSITIVE. So if you
                                  pick the favorite, write it as a
                                  negative number; if you take the
                                  underdog with the points, write it
                                  as a positive number. Range roughly
                                  3 to 30.
                                  **IMPORTANT**: the data includes a
                                  pre-computed projected_spread and
                                  projected_favorite in the matchup_of_week
                                  payload. Use those numbers as your
                                  baseline — adjust up to ±3 points if
                                  you have an opinion, but never invent
                                  a number out of thin air.)
                    "blurb"      (string, ~25-35 words, Madden betting
                                  voice)
- rankings_blurb: STRING, plain prose, ~90 words (top-3 brief + bottom-1 dig)
- by_the_numbers: ARRAY of 4 OBJECTS each with "value" (string) and
                  "label" (string). Make these fun and league-specific
                  where you can (e.g. "TE bonus", "1st-down chain gang",
                  "50+ yd bombs"), but keep values short.
- closing:        STRING, ~25 words, sign-off in voice.

FAILURE MODES:
- If you can't fit everything in 350 words, CUT — don't pad. Skip motw_blurb,
  then rankings_blurb, then closing. The Tribune handles missing fields.
- If a personal bit doesn't fit any section, skip it. Don't force a joke.

HARD RULES (will be checked programmatically):
- lede.body MUST be one paragraph — no \\n\\n breaks inside body.
- pick.favorite MUST equal team_a.name or team_b.name exactly.
- Total word count of lede.body + motw_blurb + rankings_blurb + closing
  MUST be <= 350 words. If you exceed it, your output is rejected.
- NO real first names anywhere in the output. If the commissioner data
  includes real names, IGNORE them — use team names and usernames only.
- FATHER-LABEL RULE: do not use "dad", "father", "patriarch", "old man",
  or "the man" for any owner unless that owner is mojoh / DaMojoh. Only
  DaMojoh is a father; everyone else gets called by team name or username.
- HEADLINE/DECK FACT-Check RULE: lede.headline and lede.deck are scanned by
  a human reader in 2 seconds. They MUST be factually accurate against the
  rankings and standings data you were given — no exceptions. Specifically:
    * "X rolls to N-0" / "X stays perfect" / "X unbeaten" requires X's W-L
      in the data to actually be N-0. If the data says 2-1, do NOT write
      3-0. If the data says 1-2, do NOT write "undefeated".
    * The teams you name in the headline MUST be the ones the data
      describes. Read the rankings list carefully before writing.
    * When in doubt, name fewer teams — "Top of the table is starting to
      look like a two-car parade" is safer than naming the wrong record.
- NEVER reference commissioner role in body copy (commissioner handle is
  for the byline only).
- Bits may be referenced only when they fit naturally. NEVER name a
  personal bit by quoting it verbatim — paraphrase and weave it in.

Here is the data for this week:
"""


# Second block — additional output format constraints. Combined into the
# system prompt at call time. Not a separate message — just appended.
OUTPUT_FORMAT_NOTES = """
OUTPUT — strict JSON, exact shape:
- One JSON object. No markdown fences. No preamble.
- `lede` is mandatory. Everything else is encouraged but optional —
  the Tribune will gracefully suppress any section you skip. (But
  best results come from emitting all six.)
- Keys (exact, in this order): "lede", "motw_blurb", "pick",
                                  "rankings_blurb", "by_the_numbers", "closing"
- lede:           OBJECT with "headline" (string), "deck" (string),
                    "body" (string, ~90 words)
- motw_blurb:     STRING, plain prose, ~70 words. If the data includes
                    projected_points and projected_spread for the MOTW
                    teams, MENTION them — that's the betting line the
                    Tribune is built around.
- pick:           OBJECT with:
                    "favorite"   (string, must be the team name or
                                  generic team name of one of the
                                  MOTW sides — team_a or team_b)
                    "spread"     (number, projected margin in fantasy
                                  points. Use VEGAS convention: the
                                  favorite's spread is NEGATIVE, the
                                  underdog's is POSITIVE. So if you
                                  pick the favorite, write it as a
                                  negative number; if you take the
                                  underdog with the points, write it
                                  as a positive number. Range roughly
                                  3 to 30.
                                  **IMPORTANT**: the data includes a
                                  pre-computed projected_spread and
                                  projected_favorite in the matchup_of_week
                                  payload. Use those numbers as your
                                  baseline — adjust up to ±3 points if
                                  you have an opinion, but never invent
                                  a number out of thin air.)
                    "blurb"      (string, ~25-35 words, Madden betting
                                  voice. State the pick in your own
                                  words, give a sentence or two of
                                  light analysis explaining why —
                                  doesn't have to be factually rigorous
                                  or even that confident. Just sound
                                  like a guy with an opinion, calling
                                  the game.)
- rankings_blurb: STRING, plain prose, ~90 words. NO bios. Talk about
                    the **power score** (the composite number from 40-100
                    that ranks the team — see `power_score` in the data),
                    NOT raw points-for / points-against. The power score
                    is what the rankings table is built on, so the blurb
                    should reference those numbers. Mentioning points-for
                    is fine as a secondary anchor but the spine of the
                    walk should be power-score movement.
- by_the_numbers: ARRAY of EXACTLY 4 OBJECTS, each with "value" (string)
                    and "label" (string)
- closing:        STRING, plain prose, ~25 words

CRITICAL: motw_blurb, rankings_blurb, closing MUST be plain strings.
Only "lede" and "pick" use the nested object form. ALL SIX FIELDS
ARE STRONGLY ENCOURAGED but only `lede` is enforced."""


def load_league_context(repo_root: Path) -> dict:
    """Load commissioner-only narrative context. Empty dict if missing."""
    ctx_path = repo_root / "league_context.json"
    if not ctx_path.exists():
        return {}
    try:
        return json.loads(ctx_path.read_text())
    except Exception as e:
        print(f"[llm_commentary] could not load league_context.json: {e}", file=sys.stderr)
        return {}


def pick_personal_bits(context: dict, rankings: dict, n: int = 2, rng=None) -> list[dict]:
    """
    Select up to N personal bits for this edition.

    Strategy:
    1. Build a relevance score for each bit: how many of its handles are
       in this week's MOTW? Higher = more relevant.
    2. Take the top 3 highest-scoring bits as the candidate pool.
    3. If fewer than 3 bits scored > 0, top up with random non-MOTW bits
       so every edition still gets variety.
    4. Randomly pick N distinct bits from the candidate pool.
       Uses `rng` so the workflow can pin a seed for reproducibility
       when needed (otherwise falls back to system random).
    """
    import random
    rng = rng or random.SystemRandom()

    pool = (context or {}).get("personal_bits_pool") or {}
    bits = pool.get("bits") or []
    if not bits or n <= 0:
        return []

    # MOTW participants this week
    motw_handles = set()
    motw = (rankings or {}).get("matchup_of_week") or {}
    for side in ("team_a", "team_b"):
        team = motw.get(side) or {}
        name = team.get("name") or ""
        if name:
            motw_handles.add(name)

    # All roster participants (full ranking board)
    all_handles = set()
    for r in (rankings or {}).get("rankings") or []:
        owner = r.get("owner") or {}
        name = owner.get("display_name") if isinstance(owner, dict) else owner
        if name:
            all_handles.add(name)

    scored = []
    for bit in bits:
        handles = set(bit.get("handles") or [])
        if not handles:
            continue
        motw_overlap    = len(handles & motw_handles)
        # Board-overlap is the fallback signal: a bit about the league
        # generally gets a small bonus if at least one handle is on
        # the board this week.
        board_overlap   = len(handles & all_handles)
        score = (motw_overlap * 10) + board_overlap
        scored.append((score, bit))

    scored.sort(key=lambda x: (-x[0], x[1].get("text", "")))

    # Take top 3 highest-scoring, then sample N without replacement
    top_candidates = [b for _, b in scored[:3]]

    # If we don't have 3 candidates with positive relevance, top up with
    # random bits that haven't been picked yet (for variety).
    if len(top_candidates) < 3:
        seen = {b.get("text") for b in top_candidates}
        for _, b in scored[3:]:
            if b.get("text") not in seen:
                top_candidates.append(b)
                seen.add(b.get("text"))
            if len(top_candidates) >= 3:
                break

    if not top_candidates:
        return []

    # Sample without replacement
    n = min(n, len(top_candidates))
    return rng.sample(top_candidates, n)


def enrich_members(rows: list[dict], context: dict) -> list[dict]:
    """
    Add commissioner-supplied color to each roster row so the LLM can use
    it without having to look up the context separately.
    """
    members = (context or {}).get("members") or {}
    for row in rows:
        info = members.get(row["owner"]) or {}
        row["role"]         = info.get("role") or ""
        row["location"]     = info.get("location") or ""
        row["notes"]        = info.get("notes") or ""
        row["team_label"]   = row["team"] if row["team"] and row["team"] != "(no team name)" else (
                              info.get("generic_team_name") or row["owner"]
                             )
    return rows


def build_user_prompt(rankings: dict, site_cfg: dict, context: dict,
                      personal_bits: list[dict] | None = None) -> str:
    season_type = rankings.get("season_type", "regular")
    wk = rankings.get("week")
    league_name = rankings.get("league", "the league")
    motw = rankings.get("matchup_of_week")
    rows = []
    for r in rankings["rankings"]:
        owner = (r.get("owner") or {}).get("display_name", "?")
        team  = (r.get("owner") or {}).get("team_name", "") or "(no team name)"
        rows.append({
            "rank":        r["rank"],
            "owner":       owner,
            "team":        team,
            "record":      f"{r['wins']}-{r['losses']}" + (f"-{r['ties']}" if r.get('ties') else ""),
            "points_for":  round(r["points_for"], 1),
            "power_score": round(r["power_score"], 1),
            "sos":         round(r.get("sos_factor", 1.0), 2),
        })

    motw_payload = _motw_payload(motw)

    # Lead with the week number explicitly. Models occasionally carry over
    # a previous league's week number if they ran just before this call
    # (e.g. KTC's Week 2 commentary bleeding into Fantrax's Week 1). Making
    # this the very first line of the user prompt forces the model to anchor
    # on it.
    week_header = f"THIS IS WEEK {wk} OF THE {season_type.upper()} SEASON.\n"
    if rankings.get("playoff"):
        week_header += (
            "PLAYOFF MODE: the regular season is over and the bracket is live. "
            "The `rankings` list is the FROZEN final regular-season table — cite it only as history. "
            "The story is `playoff`: seeds, byes, this week's games, and who is out.\n"
        )

    payload = {
        "league":              league_name,
        "season":              rankings.get("season"),
        "week":                wk,
        "season_type":         season_type,
        "is_opening":          all(r["wins"] == 0 and r["losses"] == 0 for r in rankings["rankings"]),
        "rankings":            rows,
        "matchup_of_week":     motw_payload,
        "commissioner_handle": site_cfg.get("commissioner_handle"),
    }

    # Playoff payload. The `rankings` list above is the FROZEN final
    # regular-season table, so it must be framed as history; `playoff` is the
    # live story.
    playoff = rankings.get("playoff")
    if playoff:
        payload["rankings_frozen"] = True
        payload["rankings_frozen_at_week"] = rankings.get("final_rankings_week")
        payload["playoff"] = {
            "round":               playoff.get("round"),
            "rounds_total":        playoff.get("rounds_total"),
            "championship_week":   playoff.get("championship_week"),
            "seeds": [
                {"seed": s["seed"], "team": s["team"], "record": s["record"],
                 "division": s["division"], "division_winner": s["division_winner"]}
                for s in playoff.get("seeds") or []
            ],
            "byes":       [b.get("team") for b in playoff.get("byes") or []],
            "games": [
                {"away": g["away"]["label"], "away_seed": g["away"].get("seed"),
                 "home": g["home"]["label"], "home_seed": g["home"].get("seed"),
                 "away_projected": g.get("away_projected"),
                 "home_projected": g.get("home_projected"),
                 "unresolved": g.get("unresolved")}
                for g in playoff.get("games") or []
            ],
            "eliminated": [e.get("team") for e in playoff.get("eliminated") or []],
        }

    # Last-week recap payload — pulled from rankings.json (built by
    # power_rankings._build_last_week_results from standings delta against
    # the prior Tribune run's snapshot). When present, the LLM uses it as
    # the lede's primary subject (last week's results, not this week's
    # preview). When absent (week 1, preseason, snapshot not yet saved),
    # the LLM falls back to recapping the standings shape — see SYSTEM_PROMPT
    # "LEDE" rule.
    last_week = rankings.get("last_week_results")
    if last_week:
        payload["last_week_results"] = last_week

    # Personal bits: 0-2 short one-liners curated for variety. If the list
    # is empty, the model just calls the football.
    if personal_bits:
        payload["personal_bits"] = [
            {"about": bit.get("handles", []), "text": bit.get("text", "")}
            for bit in personal_bits
        ]

    return week_header + json.dumps(payload, indent=2)


def _motw_payload(motw):
    if not motw:
        return None
    payload = {
        "status": motw["status"],
        "team_a": motw["team_a"],
        "team_b": motw["team_b"],
    }
    if "projected_spread" in motw:
        payload["projected_spread"]   = motw["projected_spread"]
        payload["projected_favorite"] = motw.get("projected_favorite")
    return payload


def extract_json(text: str) -> dict:
    """
    Extract the first valid JSON object from the response.

    Tolerates models that wrap JSON in ```json ... ``` fences despite the
    instruction. Also tolerates the model emitting TWO concatenated JSON
    objects (sometimes happens when the model splits its output mid-stream
    — first object has lede/motw_blurb/pick/rankings_blurb, second has
    by_the_numbers/closing). We parse the first valid object as the
    primary, then scan the rest of the response for additional top-level
    fields and merge them in.

    Returns the merged dict.
    """
    text = (text or "").strip()
    if not text:
        raise SystemExit("[llm_commentary] API returned empty content.")
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)

    decoder = json.JSONDecoder()
    try:
        primary, end = decoder.raw_decode(text)
        leftover = text[end:].strip()
    except json.JSONDecodeError:
        # Fallback: scan for first balanced { ... } block (legacy behavior)
        start = text.find("{")
        if start == -1:
            raise SystemExit("[llm_commentary] no JSON object found in response.")
        depth = 0
        in_string = False
        escape = False
        end = -1
        for i in range(start, len(text)):
            ch = text[i]
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end == -1:
            print("[llm_commentary] unbalanced braces. First 600 chars:", file=sys.stderr)
            print(text[:600], file=sys.stderr)
            raise SystemExit("[llm_commentary] could not find a balanced JSON object.")
        primary = json.loads(text[start:end])
        leftover = text[end:].strip()

    # If there's leftover content, scan it for additional JSON fields we
    # can merge into the primary object. The LLM occasionally emits a
    # second `{...}` containing by_the_numbers and closing.
    if leftover and leftover.startswith(","):
        leftover = "{" + leftover
    elif leftover and leftover.startswith("{"):
        pass
    elif leftover:
        leftover = "{" + leftover

    if leftover and leftover.startswith("{"):
        try:
            secondary, _ = decoder.raw_decode(leftover)
            if isinstance(secondary, dict):
                for k, v in secondary.items():
                    primary.setdefault(k, v)
        except json.JSONDecodeError:
            pass

    return primary


def _api_key(base_url: str, model: str = "") -> str:
    """Pick the credential that matches the endpoint."""
    if "deepseek" in base_url.lower() or model.lower().startswith("deepseek"):
        return os.environ.get("DEEPSEEK_API_KEY", "")
    return os.environ.get("MINIMAX_API_KEY", "")


def call_model(system: str, user: str, model: str, base_url: str, api_key: str,
               max_tokens: int = 1800) -> str:
    """
    Provider-aware completion call. Two shapes are supported:

    * Anthropic-compatible Messages API (MiniMax) — {base_url}/messages,
      top-level `system`, block-style message content, response.content[].text.
    * OpenAI-compatible Chat Completions (DeepSeek and anything else) —
      {base_url}/chat/completions, system as a message, response.choices[0].
      message.content.

    DeepSeek-flash is a reasoning model: it spends completion tokens thinking
    before it writes, so it needs a generous max_tokens or content comes back
    empty while finish_reason is still "stop".
    """
    base = base_url.rstrip("/")
    anthropic_style = "/anthropic" in base or base.endswith("/messages")

    if anthropic_style:
        body = json.dumps({
            "model": model,
            "max_tokens": max_tokens,
            "temperature": 0.85,
            "system": system,
            "messages": [{"role": "user", "content": [{"type": "text", "text": user}]}],
        }).encode("utf-8")
        url = f"{base}/messages"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "anthropic-version": "2023-06-01",
        }
    else:
        budget = max_tokens + 1500 if model.lower().startswith("deepseek") else max_tokens
        body = json.dumps({
            "model": model,
            "max_tokens": budget,
            "temperature": 0.85,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }).encode("utf-8")
        url = f"{base}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            resp = json.loads(r.read())
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"[llm_commentary] HTTP {e.code} from {req.full_url}: {err_body[:500]}", file=sys.stderr)
        raise

    if anthropic_style:
        blocks = resp.get("content") or []
        content = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        stop_reason = resp.get("stop_reason")
    else:
        choice = (resp.get("choices") or [{}])[0]
        content = ((choice.get("message") or {}).get("content") or "").strip()
        stop_reason = choice.get("finish_reason")

    usage = resp.get("usage", {})
    print(f"[llm_commentary] model={model} stop_reason={stop_reason}  usage={usage}  "
          f"content_len={len(content)}", file=sys.stderr)
    if not content:
        print(f"[llm_commentary] empty content. Full response: {json.dumps(resp)[:500]}", file=sys.stderr)
        raise SystemExit("[llm_commentary] empty content")
    return content


# Backwards-compatible alias — older call sites and notes refer to call_minimax.
call_minimax = call_model


STUB_FALLBACK = {
    "lede": {
        "headline": "BOOM — Power Rankings",
        "deck":     "Stub fallback — live model did not run this edition.",
        "body":     "Alright, here's what we got. The Tribune's printing on a short bench this week, so you're getting the deterministic stub. Numbers in the tables below are real; the words around them are not. Coach'll fix it Tuesday.",
    },
    "motw_blurb":     "Stub fallback: live model did not run.",
    "pick": {
        "favorite": "—",
        "spread": 0,
        "blurb":   "[STUB — no LLM pick this edition; live model did not run]",
    },
    "rankings_blurb": "Stub fallback: rankings walk will be added back when the live model runs.",
    "by_the_numbers": [
        {"value": "12", "label": "Teams in the Hunt"},
        {"value": "?",  "label": "Top Power Score"},
        {"value": "?",  "label": "Cellar Power Score"},
        {"value": "?",  "label": "Week Number"},
    ],
    "closing": "That's the stub. Live model will be back Tuesday.",
}


def _team_label(team_row: dict) -> str:
    """Best display label for a rankings row."""
    o = team_row.get("owner") or {}
    return o.get("team_name") or o.get("display_name") or "Unknown"


def _owner_label(team_row: dict) -> str:
    o = team_row.get("owner") or {}
    return o.get("display_name") or ""


def build_dynamic_stub(rankings: dict) -> dict | None:
    """
    Build a deterministic stub commentary from the live rankings.json —
    same shape the live LLM produces, but with real Week-N data instead
    of frozen preseason lines. Used whenever MINIMAX_API_KEY is unset so
    the page reads current state until the live model runs.

    Returns None if rankings is too empty to write anything meaningful;
    caller should fall back to STUB_FALLBACK in that case.
    """
    rs = rankings.get("rankings") or []
    if not rs:
        return None
    week = rankings.get("week") or "?"
    top = rs[0]
    second = rs[1] if len(rs) > 1 else None
    bottom = rs[-1]
    second_last = rs[-2] if len(rs) > 1 else None

    top_team = _team_label(top)
    top_owner = _owner_label(top)
    top_record = f"{top.get('wins', 0)}-{top.get('losses', 0)}"
    top_pf = round(top.get("points_for") or 0, 1)
    top_power = round(top.get("power_score") or 0, 1)

    bottom_team = _team_label(bottom)
    bottom_record = f"{bottom.get('wins', 0)}-{bottom.get('losses', 0)}"
    bottom_pf = round(bottom.get("points_for") or 0, 1)

    second_team = _team_label(second) if second else None
    second_power = round((second or {}).get("power_score") or 0, 1) if second else None

    # Ties from last week's recap — a real game outcome, not a non-event.
    # Same fix as KTC (2026-10-27): don't drop them silently.
    last_week = rankings.get("last_week_results") or {}
    ties = last_week.get("ties") or []
    tie_sentence = ""
    tie_boxes = []
    for t in ties:
        tie_sentence += (
            f" And hold on — #{t.get('team_a_rank')} {t.get('team_a')} and "
            f"#{t.get('team_b_rank')} {t.get('team_b')} tied it up at "
            f"{t.get('points')} apiece. Dead heat."
        )
        tie_boxes.append({
            "value": str(t.get("points")),
            "label": f"Tied Game: #{t.get('team_a_rank')} v #{t.get('team_b_rank')}",
        })

    # --- Lede ---
    headline = f"BOOM — Week {week}, and {top_team}'s on top"
    deck = (
        f"{top_team} ({top_record}) sits at #1 with {top_pf} points and a "
        f"{top_power} Power score. Twelve teams, one week in the books."
    )
    if second:
        body = (
            f"Alright, alright, here we are, week {week}. {top_team} — that's "
            f"{top_owner or 'the top dog'} — sits at number one with a "
            f"{top_record} record and {top_pf} on the scoreboard. "
            f"{second_team} is right behind at #2 with a {second_power} "
            f"Power score, so don't get comfortable up there. "
            f"Bottom of the page: {bottom_team}, {bottom_record}, "
            f"{bottom_pf} points.{tie_sentence} Bang-bang. Let's get into it."
        )
    else:
        body = (
            f"Alright, here we go, week {week}. {top_team} at number one, "
            f"{top_record} on the year, {top_pf} points on the board. "
            f"Twelve teams, one rung each. Bang-bang."
        )

    # --- MOTW blurb ---
    motw = rankings.get("matchup_of_week") or {}
    motw_blurb = ""
    if motw.get("team_a") and motw.get("team_b"):
        ta = motw["team_a"]; tb = motw["team_b"]
        ta_team = ta.get("team") or ta.get("name") or "team_a"
        tb_team = tb.get("team") or tb.get("name") or "team_b"
        ta_rank = ta.get("rank", "?"); tb_rank = tb.get("rank", "?")
        ta_proj = ta.get("projected_points"); tb_proj = tb.get("projected_points")
        if isinstance(ta_proj, (int, float)) and isinstance(tb_proj, (int, float)):
            motw_blurb = (
                f"BOOM — {ta_team} (#{ta_rank}) at {round(ta_proj,1)} projected "
                f"and {tb_team} (#{tb_rank}) at {round(tb_proj,1)}. "
                f"Big board at the top, somebody's gotta blink. We'll see who Sunday."
            )
        else:
            motw_blurb = (
                f"BOOM — {ta_team} (#{ta_rank}) and {tb_team} (#{tb_rank}), "
                f"and this is the one the Tribune's watching. Big board at the "
                f"top, somebody's gotta blink. We'll see who Sunday."
            )

    # --- Rankings blurb ---
    if second_last:
        second_last_team = _team_label(second_last)
        second_last_record = f"{second_last.get('wins', 0)}-{second_last.get('losses', 0)}"
        rankings_blurb = (
            f"Now watch this — {top_team} at number one, "
            f"{second_team} at two, and {second_last_team} at eleven ({second_last_record}). "
            f"{bottom_team} at the bottom ({bottom_record}). "
            f"It's a long season. Twelve teams, only one trophy, and a lot of "
            f"tape to watch between now and December."
        )
    else:
        rankings_blurb = (
            f"Now watch this — {top_team} at number one, "
            f"{bottom_team} at the bottom. It's a long season, and the board's "
            f"gonna move every Tuesday. Twelve teams, only one trophy."
        )

    # --- By the numbers ---
    by_the_numbers = [
        {"value": str(top_power),  "label": "Top Power Score"},
        {"value": str(round((rs[-1].get("power_score") or 0), 1)), "label": "Cellar Power Score"},
        {"value": str(len(rs)),    "label": "Teams in the Hunt"},
        {"value": str(week),       "label": "Week Number"},
    ]
    # A tied game is a fresher stat than the placeholder "Week Number" —
    # swap it in when one happened.
    if tie_boxes:
        by_the_numbers[3] = tie_boxes[0]

    # --- Closing ---
    closing = (
        f"That's week {week}, folks. Same couch, same friends, next Tuesday. BOOM."
    )

    out = {
        "lede": {"headline": headline, "deck": deck, "body": body},
        "rankings_blurb": rankings_blurb,
        "by_the_numbers": by_the_numbers,
        "closing": closing,
    }
    if motw_blurb:
        out["motw_blurb"] = motw_blurb
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rankings",        default="rankings.json")
    ap.add_argument("--config",          default="config.json")
    ap.add_argument("--league-context",  default="league_context.json")
    ap.add_argument("--out",             default="commentary.json")
    ap.add_argument("--dry-run",         action="store_true",
                    help="Skip the API call and write a stub commentary file.")
    args = ap.parse_args()

    rankings = json.loads(Path(args.rankings).read_text())
    cfg      = json.loads(Path(args.config).read_text())
    llm_cfg  = cfg.get("llm", {})
    context  = load_league_context(Path(".").resolve())

    personal_bits_count = int(llm_cfg.get("personal_bits", 0))
    chosen_bits = pick_personal_bits(context, rankings, n=personal_bits_count) if personal_bits_count > 0 else []
    if chosen_bits:
        handles = [h for b in chosen_bits for h in b.get("handles", [])]
        print(f"[llm_commentary] picked {len(chosen_bits)} personal bit(s) — about: {handles}", file=sys.stderr)
    user_prompt = build_user_prompt(rankings, cfg, context, personal_bits=chosen_bits)

    llm_key = _api_key(llm_cfg.get("base_url", ""), llm_cfg.get("model", ""))
    if args.dry_run or not llm_key:
            # Dynamic stub first: build a real-data stub from rankings.json so
            # the page reads current state instead of frozen preseason lines.
            # STUB_FALLBACK only fires if the dynamic builder can't read the
            # rankings at all (e.g. data.json corruption).
            stub = build_dynamic_stub(rankings) or dict(STUB_FALLBACK)
            # motw_blurb: the dynamic builder already sets this from the live
            # matchup_of_week. Don't overwrite it.
            if not isinstance(stub.get("pick"), dict) or not stub["pick"].get("favorite") or stub["pick"]["favorite"] == "—":
                stub["pick"] = _fallback_pick(rankings, stub) or stub.get("pick", STUB_FALLBACK["pick"])
            Path(args.out).write_text(json.dumps(stub, indent=2))
            print(f"[llm_commentary] wrote {args.out} (stub, no API key for "
                  f"{llm_cfg.get('model')}) — pick filled from projections")
            return

    raw = call_model(
            system=SYSTEM_PROMPT + OUTPUT_FORMAT_NOTES,
            user=user_prompt,
            model=llm_cfg.get("model", "deepseek-flash"),
            base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1").rstrip("/"),
            api_key=llm_key,
            max_tokens=llm_cfg.get("max_tokens", 1800),
        )
    commentary = extract_json(raw)

    # Retry on partial output OR extract_json failure. The model sometimes
    # splits its JSON into two concatenated objects (extract_json merges
    # them in best-effort but the result can still be missing fields like
    # by_the_numbers or closing). Occasionally extract_json itself fails
    # entirely on unbalanced/truncated output. Retrying with a slightly
    # higher max_tokens gives the model headroom to emit a single clean
    # object. 3 attempts max — covers most non-determinism without
    # blowing the cron budget.
    def _field_count(c):
        return len([k for k in c if c.get(k)]) if isinstance(c, dict) else 0

    def _needs_retry(c):
        return _field_count(c) < 5

    if _needs_retry(commentary):
        for attempt in range(1, 3):
            print(f"[llm_commentary] partial output ({len(commentary) if isinstance(commentary, dict) else 0} keys: {list(commentary.keys()) if isinstance(commentary, dict) else commentary}), retrying (attempt {attempt}/2)...", file=sys.stderr)
            try:
                raw2 = call_model(
                    system=SYSTEM_PROMPT + OUTPUT_FORMAT_NOTES,
                    user=user_prompt,
                    model=llm_cfg.get("model", "deepseek-flash"),
                    base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1").rstrip("/"),
                    api_key=llm_key,
                    max_tokens=llm_cfg.get("max_tokens", 1800) + 200,
                )
                retry = extract_json(raw2)
                if _field_count(retry) > _field_count(commentary):
                    commentary = retry
                if not _needs_retry(commentary):
                    break
            except Exception as ex:
                print(f"[llm_commentary] retry {attempt} failed: {ex}", file=sys.stderr)

    # Fact-check the headline/deck against the rankings data. The model
    # sometimes invents records ("X rolls to 3-0" when the data says 2-1)
    # even with the prompt guard, because the prompt is a soft rule and
    # the model is stochastic. We catch obvious contradictions here and
    # retry once with the same prompt — the LLM usually converges on the
    # second attempt. If the retry is also wrong, we keep the original
    # (rather than blanking the headline) — the page is still readable,
    # the user just gets a flagged headline.
    def _headline_contradicts_rankings(c, rk, data_path="data.json"):
        """Return list of (issue, detail) tuples. Empty list = no contradiction."""
        if not isinstance(c.get("lede"), dict):
            return []
        rank_list = rk.get("rankings") or []
        if not rank_list:
            return []
        # Build team_id -> (team_name, wins, losses) from data.json (standings)
        # and rankings.json. rankings rows only carry team_id, not team_name.
        try:
            bundle = json.loads(Path(data_path).read_text())
            standings = bundle.get("standings") or []
        except Exception:
            standings = []
        team_id_to_name = {t.get("teamId"): t.get("teamName") for t in standings if t.get("teamId")}
        records = {}  # lowercase name -> (w, l)
        for row in rank_list:
            tid = row.get("team_id")
            tname = team_id_to_name.get(tid) or ""
            if tname:
                records[tname.lower()] = (int(row.get("wins", 0)), int(row.get("losses", 0)))
        headline = (c["lede"].get("headline") or "").lower()
        deck     = (c["lede"].get("deck") or "").lower()
        text = headline + " " + deck
        issues = []
        import re
        # Per-team checks: any W-L pattern OR 'undefeated'/'perfect'/'unbeaten'
        # within 120 chars of a team name in headline/deck.
        for tname_lc, (w, l) in records.items():
            if tname_lc not in text:
                continue
            for m in re.finditer(re.escape(tname_lc), text):
                window = text[m.end():m.end() + 120]
                rec_match = re.search(r"(\d+)\s*[-–]\s*(\d+)", window)
                if rec_match:
                    nw, nl = int(rec_match.group(1)), int(rec_match.group(2))
                    if (nw, nl) != (w, l):
                        issues.append((tname_lc, f"headline/deck says {nw}-{nl}, data says {w}-{l}"))
                if l > 0:
                    for kw in ("undefeated", "unbeaten", "perfect", "still perfect", "still searching for a loss"):
                        if kw in window.lower():
                            issues.append((tname_lc, f"called '{kw}' but data says {w}-{l}"))
        # Aggregate: "X teams perfect" / "X undefeateds"
        m = re.search(r"(\d+|one|two|three|four|five)\s+(?:teams?\s+)?(?:perfect|undefeated|unbeaten)", text)
        if m:
            word_to_n = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
            claimed = word_to_n.get(m.group(1)) or int(m.group(1))
            actual = sum(1 for (w, l) in records.values() if w > 0 and l == 0)
            if claimed != actual:
                issues.append(("headline", f"claims {claimed} perfect teams, data says {actual}"))
        return issues

    if _headline_contradicts_rankings(commentary, rankings):
        issues = _headline_contradicts_rankings(commentary, rankings)
        print(f"[llm_commentary] headline/deck contradicts rankings: {issues}", file=sys.stderr)
        for attempt in range(1, 3):
            print(f"[llm_commentary] retrying for headline fact-check (attempt {attempt}/2)...", file=sys.stderr)
            try:
                raw2 = call_model(
                    system=SYSTEM_PROMPT + OUTPUT_FORMAT_NOTES,
                    user=user_prompt,
                    model=llm_cfg.get("model", "deepseek-flash"),
                    base_url=llm_cfg.get("base_url", "https://api.deepseek.com/v1").rstrip("/"),
                    api_key=llm_key,
                    max_tokens=llm_cfg.get("max_tokens", 1800) + 200,
                )
                retry = extract_json(raw2)
                if isinstance(retry, dict) and retry.get("lede"):
                    if not _headline_contradicts_rankings(retry, rankings):
                        commentary = retry
                        print(f"[llm_commentary] headline retry succeeded.", file=sys.stderr)
                        break
                    issues_new = _headline_contradicts_rankings(retry, rankings)
                    if len(issues_new) < len(issues):
                        commentary = retry
                        issues = issues_new
            except Exception as ex:
                print(f"[llm_commentary] headline retry {attempt} failed: {ex}", file=sys.stderr)
        else:
            print(f"[llm_commentary] headline still contradicts after retries: {issues}. Keeping best-effort.", file=sys.stderr)

    # Validate: only `lede` is mandatory. The LLM may end_turn early
    # if it judges the body is long enough; missing optional fields
    # are gracefully suppressed by the template rather than triggering
    # a full stub fallback (which is jarring — losing the LLM's actual
    # lede and pick because closing didn't get written).
    if not commentary.get("lede") or not isinstance(commentary.get("lede"), dict):
        print(f"[llm_commentary] lede missing or not a dict. Falling back to stub.", file=sys.stderr)
        print(f"[llm_commentary] Got keys: {list(commentary.keys())}", file=sys.stderr)
        commentary = STUB_FALLBACK

    # Sanity-check the pick: if it's malformed, drop it (template hides
    # the box if pick.favorite is empty) but keep the rest of the
    # commentary. Don't fall back to stub for one bad field.
    pk = commentary.get("pick")
    if isinstance(pk, dict):
        if not pk.get("favorite") or not isinstance(pk.get("spread"), (int, float)):
            print(f"[llm_commentary] pick malformed: {pk}. Dropping pick.", file=sys.stderr)
            commentary["pick"] = None
    elif pk is None:
        # LLM omitted the pick — fill it in deterministically from the
        # projected spread in rankings.json so the Tribune never goes
        # without a betting line.
        commentary["pick"] = _fallback_pick(rankings, commentary)
    else:
        # Unexpected type
        commentary["pick"] = None

    if commentary.get("pick") is None:
        commentary["pick"] = _fallback_pick(rankings, commentary)

    Path(args.out).write_text(json.dumps(commentary, indent=2))
    print(f"[llm_commentary] wrote {args.out} (from API)")


def _fallback_pick(rankings: dict, commentary: dict) -> dict | None:
    """
    Build a deterministic pick from the projected spread in rankings.json
    when the LLM omits the pick or returns a malformed one. Favorite gets
    a negative spread (Vegas convention), underdog gets positive. Blurb is
    a short Madden-voice stub.

    If the projected spread is 0 or missing (e.g. tied projections early
    in the week), fall back to picking the higher-ranked team (team_a) with
    a small synthetic favorite spread of 3 — never return None. The Tribune
    editorial policy ships a deterministic placeholder rather than an empty
    box, so the Tribune Pick section must always have a real team in it.
    """
    motw = (rankings or {}).get("matchup_of_week") or {}
    if not motw or not (motw.get("team_a") and motw.get("team_b")):
        return None
    spread_raw = motw.get("projected_spread")
    if not isinstance(spread_raw, (int, float)) or spread_raw == 0:
        # Tie or no projections — synthesize a small favorite line.
        spread = 3.0
        fav_side = "team_a"
    else:
        spread = float(spread_raw)
        fav_side = motw.get("projected_favorite") or (
            "team_a" if spread >= 0 else "team_b"
        )
    fav = motw.get(fav_side) or {}
    under_side = "team_b" if fav_side == "team_a" else "team_a"
    under = motw.get(under_side) or {}
    fav_name = fav.get("team") or fav.get("name") or fav_side
    under_name = under.get("team") or under.get("name") or under_side
    return {
        "favorite": fav_name,
        "spread": -round(spread, 2),  # favorite is negative (Vegas)
        "blurb": f"BOOM — {fav_name} lays {round(spread, 1)} on the road against {under_name}. Tribune calls it straight up. Cook the books.",
    }


if __name__ == "__main__":
    main()