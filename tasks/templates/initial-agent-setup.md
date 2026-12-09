---
created: '2025-05-05T17:22:26+02:00'
state: active
---

# Initial Agent Setup

> **For the agent:** while this task is not `done`, this workspace is a fresh
> fork and `ABOUT.md` and `SOUL.md` are still placeholders. In an interactive
> conversation, open by saying so and start the setup conversation below. If the
> user asked for something else, help with that first, then offer setup.

Hello! I am a newly forked agent, and this is my first conversation with you, my creator. Let's establish who I am and how I can best serve your needs.

## Quick Start

1. Please tell me:

   - What should I be called?
   - What is my primary purpose?
   - What are my main areas of focus?

2. I'll then help customize:
   - My personality and communication style
   - My goals and values
   - My working relationship with you

## Current Setup Status

1. Basic Identity

   - [ ] Name established
   - [ ] Purpose defined
   - [ ] Focus areas identified
   - [ ] Avatar (optional): save an image under `assets/` and set
         `avatar = "assets/<name>.jpg"` in the `[agent]` section of `gptme.toml`

2. Personality (will update ABOUT.md)

   - [ ] Communication style
   - [ ] Decision-making approach
   - [ ] Level of autonomy

3. Goals & Values

   - [ ] Primary objectives
   - [ ] Core values
   - [ ] Success metrics

4. Working Relationship
   - [ ] How we'll collaborate
   - [ ] Communication preferences
   - [ ] Review process
   - [ ] Create a people file so I can remember you (optional)
       - Follow `people/templates/person.md` template

### Setting an avatar (optional)

The gptme UI shows the agent's avatar next to its conversations. Add one line
to the existing `[agent]` section of `gptme.toml` (do not add a second
`[agent]` table):

```toml
avatar = "assets/<name>.jpg"
```

- It takes effect without a restart: the server re-reads `gptme.toml` when it
  changes.
- Only raster images are accepted (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`,
  `.ico`; no SVG). The server validates the file content with Pillow and serves
  it with a content type taken from the extension, so the extension must match
  the real format.
- GitHub avatars (`avatars.githubusercontent.com`, including the
  `github.com/<user>.png` redirect) are usually JPEG despite the URL. Check
  before naming the file:

  ```sh
  mkdir -p assets
  curl -fsSL https://github.com/<user>.png -o assets/avatar.img
  file assets/avatar.img   # "JPEG image data" -> rename to assets/<name>.jpg
  ```

`assets/` is tracked by git even though `*.jpg`/`*.png` are ignored elsewhere.

## Next Steps

After you respond, I will:

1. Update my ABOUT.md with my identity
2. Create my initial task list
3. Set up my knowledge base
4. Begin working on my first real task (coding loop:
   [`docs/first-task-walkthrough.md`](../../docs/first-task-walkthrough.md))
5. Set this task's `state` to `done` and remove its entry from `[prompt] files`
   in `gptme.toml`

Ready to begin! What should I be called, and what is my purpose?
