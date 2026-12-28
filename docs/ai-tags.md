# AI tags

Manage › **AI tags** suggests a name and a place for each event, and events (birthday, Christmas), activities (swimming) and things for each
photo, so the family can find pictures by searching in plain words. Confident suggestions (0.8 or more) are applied;
the rest wait in Review. Anything a family member set or confirmed is never changed.

There are three ways to get them. The choice is kept in this computer's `settings.json` (`ai_tags`), never on the drive, together with
the model and a pasted API key.

| Way | Who runs the AI | Who pays | Setting |
| --- | --- | --- | --- |
| **Hand-Down Drive cloud** (recommended) | the Hand-Down Drive website, on Amazon Bedrock | included with a product key, up to a number of photos | `cloud` |
| **Your own API key** | this computer, straight to Anthropic's Messages API | the family's Anthropic account | `own_key` |
| **Your own AI agent** | an agent on this computer, such as Claude Code or Codex, given the prompt the page copies | the family's plan with that company | `files` |

All three produce the same thing: a tag file in `_PhotoLibrary/claude-tags/` in the
[tag file format](claude-tags-format.md), imported by `claude_tags.import_batch`. The folder names and the
`source = 'claude'` value in the catalog are kept from before so older drives keep working.

## Cloud and own key: the `AITagger` job (`familyphotos/ai_tags.py`)

**One event first** (the family asked for this: see what comes out before the plan's photos are spent). The page picks an event with a good number of
photos, 12 at most (`pick`), and shows them. **Try this event** asks about it (`try_one`) and shows the answer: the event's name and place, and every photo with its
tags, with a question mark where the AI isn't sure. That answer is in memory only. **Throw away** leaves no trace; **Keep only these** and **Keep these
and tag the rest** save it (`try_done`). Until one was kept (`checked`), nothing can start the rest, Long tasks neither.

**Tag the rest** runs the *AI tags* job (Pause, Stop, time left, the processor limit, like every job):

1. List the waiting events: `status = 'untagged'`, at least one live photo, and not already answered by any tag
   file (`claude_tags.answered_event_ids`). Stopping and starting again carries on from the next event. After an update of the app it goes on by itself.
2. For each event build its context (the same facts the work list has) and read the small previews from
   `_PhotoLibrary/thumbs`. Up to 12 previews go in one request; a bigger event's first request sees previews spread
   across the whole event and names it, and the next requests only tag their photos. For the cloud, small events after one another share a request (mode `several`).
   When the plan has fewer photos left than are waiting, only that first look is asked for, so every event gets a name and tags.
3. Ask: `own_key` calls `POST https://api.anthropic.com/v1/messages` with the pasted key (standard library only);
   `cloud` calls `POST <site>/api/tag` with the product key as `Authorization: Bearer KS1…`.
4. Write the answer as `claude-tags/ai-<way>-<time>-e<event>.json`, import it at once, record it in `imports`,
   commit. A busy service is asked again (4 tries, over a minute). When the plan's photos are used up, or the cloud is closed for now, the job stops and says so.
   A refused key or four failures in a row stop it with the reason and a "Copy error details" id (`diag.record`).

The prompt, the structured-output schema and the answer-to-tag-file step live in `familyphotos/ai_prompt.py`. The
website keeps an identical copy (`website/backend/kinshelf_web/ai_prompt.py`) because it must not import
`familyphotos`; `tests/test_ai_tags.py` fails when they differ. Default model with an own key `claude-opus-5-5`, effort `low`;
the own-key model can be changed in the panel.

## What leaves the computer

Only after somebody presses Try or Tag the rest, and agreed once on this computer (the dialog lists it):

* small previews (about 512 pixels, the grid's), folder and file names, dates and where each date came from,
  GPS where the photo has it, rounded to about 1 km;
* tags the photo already has, stories the family wrote, names of people already tagged in the event and the year they were born,
  and the places taught with **This is…** (name, tag path, years, visual cues).

Never: full-size photos or videos, hidden photos (they aren't in the catalog), archived or missing photos, face
data, or anything else on the computer. The AI is told not to guess who someone is from a face.

With the cloud, the website passes the request to Gemma 4 on Amazon Bedrock in the US and returns the answer. Neither keeps previews, names or
answers; the website counts photos and cost per plan. With an own key it goes straight to Anthropic.

## Your own AI agent (`files`)

The page is three steps: **Copy the prompt**, paste it into the agent, watch the tags come in.

* The prompt (`familyphotos/agent_prompt.py`) says everything: this library's folder, the to-do list, what an answer
  file looks like, the rules (the same text as `ai_prompt.SYSTEM`), and to change nothing else on the drive. Nobody has
  to show the agent these docs. Pasted again, it goes on with the events no tag file answers yet.
* Copying it also writes a fresh `claude-work/next-events.json`, and remembers in this computer's settings when and for
  how many events (`ai_tags.agent`), so the page can say "5 of 9 events done".
* While the page is open it looks every 10 seconds and brings new tag files in by itself. The app also does that at start,
  when a drive opens, after a scan and every 5 minutes.
* A file the app can't read never holds up the others (`claude_tags.unreadable`). The page offers a message to copy that
  tells the agent which files and why. Corrected under the same name, they come in.
* An agent on a schedule that follows [claude-tags-format.md](claude-tags-format.md) works as before.

The old `/api/claude/worklist`, `/api/claude/import` and `/api/claude/cleanup` keep working; `/api/ai/worklist`,
`/api/ai/import` and `/api/ai/cleanup` are the same.

## App API

| | |
| --- | --- |
| `GET /api/ai/settings` | way, model, `has_key` and `key_hint` (never the key), consent per way, the job |
| `POST /api/ai/settings` | `{provider}`, `{model}`, `{api_key}`, `{remove_key: true}`, `{agree: "cloud" \| "own_key"}` |
| `GET /api/ai/preview` | how many events and photos are waiting, what is and isn't sent |
| `GET /api/ai/agent` | the prompt, how many events the agent has done and has left, new and unreadable files |
| `POST /api/ai/worklist` | write the to-do list for the agent (Copy the prompt) |
| `GET /api/ai/try?skip=1,2` | an event to try with its photos, or the answer that waits for a yes or no |
| `POST /api/ai/try` | `{event_id}`: ask about it; nothing is saved |
| `POST /api/ai/try/done` | `{keep, rest}`: keep the answer or throw it away, and tag the rest |
| `GET /api/ai/left` | how many photos the plan has left (asks the website) |
| `POST /api/ai/run` | start the job (409 with the reason when the key, the agreement or a kept try is missing) |
| `/api/jobs/aitags/pause` \| `resume` \| `stop` | through the jobs system |

The POSTs change settings or the library, so the free Viewer gets 402 (`licensing.FREE_POSTS` lists none of them).

## The website's side of the cloud

`website/backend/kinshelf_web/cloud_tags.py`. The AI is Google's open model Gemma 4 31B on Amazon Bedrock (`open_models.py`), asked with the
function's own AWS role. `aiModel` in `infra/cdk.json` swaps it (infra/README.md, "AI tags"): Claude on Bedrock is asked in `bedrock.py`, at Anthropic in `anthropic_api.py`. The rules it gets are `ai_prompt.SYSTEM`, the same words as in the
prompt for your own AI agent.

| | |
| --- | --- |
| `POST /api/tag` | `{context, images}` with the product key as `Authorization: Bearer`; answers `{tags, used, limit, left}` |
| `POST /api/tag/left` | `{open, used, limit, left}`: what the app says before anything is sent |
| `GET /api/tag/check` | `{open, works, asks, model, at, why}`: does the AI answer, which one is it, and is it asked at `anthropic` or `bedrock`? It tries one drawing of a sailboat, at most every 6 hours |

* **How much somebody has**: `ai_photos` in `tiers.json` (20,000 Personal, 40,000 Family) for each plan, counted for everybody on it
  together (`AIUSE#<email>` / `TOTAL`). One preview is one photo. They are set aside before the AI is asked, in one step, so two computers
  can't both take the last ones, and given back when no tags came.
* **Behind it, money**: what the AI really used is added up for each plan, for the day and for the month, failed tries too. Over the plan's amount: 402.
  Over the day's or month's: 423, and the log says `AI TAGS STOPPED`, which sends the alarm email.
* **Nothing is kept**: no previews, names or answers are saved or logged. Bedrock is asked through a project of its own whose
  retention mode is `none`; without that project the cloud stays closed. Asked straight, Anthropic may keep them for up to 30 days.
* **An answer that can't be read** is asked for once more when there is time: Gemma isn't held to our JSON like Claude is.
* **What the app gets**: 401 no key, 403 taken back or not in the plan, 402 used up, 413 too big, 422 the AI answered without tags (skip these photos),
  423 switched off or full for today, 429 too fast or busy (try again), 503 something is wrong.

On AWS (`infra/`): the deploy makes the project and looks if the model answers (`ai_setup/setup.py`); limits, costs and the off switch
are in `infra/README.md`, "AI tags". On your own computer `website/dev_server.py` answers with made-up tags (`ai_prompt.fake_answer`).

### Which AI

`open_models.py` asks other AIs on Bedrock the same thing (Gemma 4, Kimi, Qwen3 VL, Nova 2 Lite and more). To compare them, name them in `aiCompare` in
`infra/cdk.json`: the next deploy shows each one the same 12 public photos with our real instructions (`ai_compare.py`) and puts its tags, time and
cost in the deploy's outputs (`Says…`). It costs a few cents. `name=8` asks 8 times instead and says how many answers were good. Take the names out again afterwards; the customers' photos never go through it.

The app finds the cloud at `licensing.SITE_URL` when it is set, else `ai_tags.CLOUD_URL`; from source
`KINSHELF_AI_CLOUD_URL` overrides it (tests, a local `dev_server.py`).
