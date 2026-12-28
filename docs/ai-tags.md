# AI tags

Manage › **AI tags** suggests a name and a place for each event, and events (birthday, Christmas), activities (swimming) and things for each
photo, so the family can find pictures by searching in plain words. Confident suggestions (0.8 or more) are applied;
the rest wait in Review. Anything a family member set or confirmed is never changed.

There are three ways to get them; the first is hidden until `ai_tags.CLOUD_OPEN` is turned on (the website needs its
own Anthropic key first, `python3 infra/deploy.py ai`). The choice is kept in this computer's `settings.json` (`ai_tags`), never on the
drive, together with the model and a pasted API key.

| Way | Who runs the AI | Who pays | Setting |
| --- | --- | --- | --- |
| **Hand-Down Drive cloud** (recommended) | the Hand-Down Drive website, on the family's behalf | included with a product key | `cloud` |
| **Your own API key** | this computer, straight to Anthropic's Messages API | the family's Anthropic account | `own_key` |
| **Your own AI agent** | an agent on this computer, such as Claude Code or Codex, given the prompt the page copies | the family's plan with that company | `files` |

All three produce the same thing: a tag file in `_PhotoLibrary/claude-tags/` in the
[tag file format](claude-tags-format.md), imported by `claude_tags.import_batch`. The folder names and the
`source = 'claude'` value in the catalog are kept from before so older drives keep working.

## Cloud and own key: the `AITagger` job (`familyphotos/ai_tags.py`)

Pressing **Start tagging** runs the *AI tags* job (Pause, Stop, time left, the processor limit, like every job):

1. List the waiting events: `status = 'untagged'`, at least one live photo, and not already answered by any tag
   file (`claude_tags.answered_event_ids`). Stopping and starting again carries on from the next event. After an update of the app it goes on by itself.
2. For each event build its context (the same facts the work list has) and read the small previews from
   `_PhotoLibrary/thumbs`. Up to 12 previews go in one request; a bigger event's first request sees previews spread
   across the whole event and names it, and the next requests only tag their photos.
3. Ask: `own_key` calls `POST https://api.anthropic.com/v1/messages` with the pasted key (standard library only);
   `cloud` calls `POST <site>/api/tag` with the product key as `Authorization: Bearer KS1…`.
4. Write the answer as `claude-tags/ai-<way>-<time>-e<event>.json`, import it at once, record it in `imports`,
   commit. A busy service is asked again (3 tries); a refused key, a used-up month or four failures in a row stop
   the job with the reason and a "Copy error details" id (`diag.record`).

The prompt, the structured-output schema and the answer-to-tag-file step live in `familyphotos/ai_prompt.py`. The
website keeps an identical copy (`website/backend/kinshelf_web/ai_prompt.py`) because it must not import
`familyphotos`; `tests/test_ai_tags.py` fails when they differ. Default model `claude-opus-5-5`, effort `low`;
the own-key model can be changed in the panel.

## What leaves the computer

Only after the family presses Start and agrees once on this computer (the dialog lists it):

* small previews (about 512 pixels, the grid's), folder and file names, dates and where each date came from,
  GPS where the photo has it;
* tags the photo already has, stories the family wrote, names and birth dates of people already tagged in the event,
  and the places taught with **This is…** (name, tag path, years, visual cues).

Never: full-size photos or videos, hidden photos (they aren't in the catalog), archived or missing photos, face
data, or anything else on the computer. The AI is told not to guess who someone is from a face.

With the cloud, the website passes the request to the Anthropic API and returns the answer; it keeps no previews,
only a count of requests per product key per month (`AIUSE#<key id>` / `<YYYY-MM>`).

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
| `POST /api/ai/run` | start the job (409 with the reason when the key or the agreement is missing) |
| `/api/jobs/aitags/pause` \| `resume` \| `stop` | through the jobs system |

The POSTs change settings or the library, so the free Viewer gets 402 (`licensing.FREE_POSTS` lists none of them).

## Deploying the cloud piece

The website route is `POST /api/tag` in `website/backend/kinshelf_web/app.py`:

1. Reads the product key from `Authorization: Bearer`, checks its signature, that it wasn't taken back, and that its
   tier doesn't say `"cloud_tags": false` in `tiers.json` (both tiers include it).
2. Checks the request (`ai_prompt.check_context`: at most 12 previews of 400 KB, 400 photos), counts it, and refuses
   (402) past `KINSHELF_AI_MONTHLY_REQUESTS` (default 3000) requests per key per month.
3. Calls the Messages API with the server's key and returns `{"tags": <tag file>, "used", "limit"}`. Anthropic
   errors are logged and answered as 503 "busy" (the app tries again); a declined or unreadable answer is 422 (the
   app skips that event).

Settings: `ANTHROPIC_API_KEY` (or SSM `<prefix>/anthropic-api-key`), `KINSHELF_AI_MODEL`, `KINSHELF_AI_EFFORT`,
`KINSHELF_AI_MONTHLY_REQUESTS`. Without an Anthropic key the local dev server (`website/dev_server.py`) answers
with made-up tags (`ai_prompt.fake_answer`), and a deployed site answers 503 "not switched on yet".

On AWS (`infra/`): `python3 infra/deploy.py ai` saves the Anthropic key in SSM and restarts the function; the stack
gives the function 70 s and CloudFront waits 60 s for it; cdk.json context `aiModel`, `aiEffort` and
`aiMonthlyRequests` reach the function's environment. Set a monthly spend limit on the Anthropic key.

The app finds the cloud at `licensing.SITE_URL` when it is set, else `ai_tags.CLOUD_URL`; from source
`KINSHELF_AI_CLOUD_URL` overrides it (tests, a local `dev_server.py`). Unreachable: the job stops with
"Couldn't reach Hand-Down Drive cloud … Check the internet connection".
