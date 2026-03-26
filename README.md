<h1 align="center">Skill Your Operations: Turn Your Any Operation into a Reusable Skill</h1>

<p align="center">
  <strong>Don't write skills. Just do it once — and let the machine replay it forever.</strong><br>
  <em>Record your real operations, auto-generate parameterized skills, replay with one command.</em>
</p>

<p align="center">
  <a href="#-demos"><img src="https://img.shields.io/badge/Demos-2_Tasks-green?style=for-the-badge" alt="Demos"></a>
  <a href="#-how-it-works"><img src="https://img.shields.io/badge/How_It_Works-Pipeline-blue?style=for-the-badge" alt="How It Works"></a>
  <a href="#-quick-start"><img src="https://img.shields.io/badge/Quick_Start-5_min-orange?style=for-the-badge" alt="Quick Start"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow?style=for-the-badge" alt="License"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-≥3.10-blue?logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/macOS-Accessibility_API-black?logo=apple&logoColor=white" alt="macOS">
  <img src="https://img.shields.io/badge/Claude-Synthesis-blueviolet?logo=anthropic&logoColor=white" alt="Claude">
</p>

---

## 🤔 The Problem: Computer-Use Agents Are Useful, but Current Approaches Have Limits

Computer-use agents that can operate applications on behalf of users are incredibly valuable. Today, there are two main approaches:

| Approach | How It Works | Limitations |
|----------|-------------|-------------|
| **Shell/CLI-based** (e.g., Claude Code, OpenClaw) | Executes shell commands to control applications | Requires CLI/API interfaces for each app; model must learn app-specific operations |
| **GUI Agent** (e.g., screenshot-based agents) | Takes screenshots, uses multimodal models to understand UI and locate elements | Relies on screenshot interpretation accuracy; precise element localization is challenging; high latency and token cost per action |

**Both approaches require the AI model to figure out *how* to operate the software at runtime** — either by knowing the right CLI commands or by visually interpreting the screen. This is expensive, slow, and error-prone.

---

## 💡 Our Idea: Skill Your Operations

**What if you just show the computer what to do — once — and it remembers how to do it forever?**

We propose a fundamentally different approach: **record a human performing the task once, automatically convert the recording into a parameterized skill (recipe), and replay it with different parameters on demand.**

For example, to create a "schedule a Tencent Meeting and email the link" skill:

1. **Record**: You perform the task once — open Tencent Meeting, create a meeting, copy the link, open your email client, compose and send.
2. **Synthesize**: Claude analyzes your recording (mouse clicks, keystrokes, accessibility context, screenshots) and generates a parameterized skill with variables like `{{recipient_email}}`, `{{recipient_name}}`, `{{email_subject}}`.
3. **Replay**: Next time, just run:
   ```bash
   skill play create-tencent-meeting-and-email-link \
     -p recipient_email=tom@gmail.com \
     -p recipient_name=Jack \
     -p subject="meeting link" \
     -p sender_name=Tom
   ```
   The skill executes instantly — no model calls, no screenshots, no guessing.

### Traditional Text-Based Skills vs. Skill Your Operations

| | Traditional (write skill manually) | **Skill Your Operations** |
|---|---|---|
| **Creation** | Write structured text/code describing each step | **Just perform the task once** |
| **Expertise needed** | Must understand skill format, AX roles, selectors | **Zero expertise — anyone can do it** |
| **Accuracy** | Depends on how well you describe each step | **Ground truth from real operations** |
| **Maintenance** | Manually update when UI changes | **Re-record in 30 seconds** |

---

## ✅ Comparison with Existing Approaches

| | Shell/CLI Agents | GUI Agents | **Skill Your Operations** |
|---|---|---|---|
| **Accuracy** | Depends on CLI availability | Depends on screenshot understanding | **Human-operated, 100% accurate** |
| **App Coverage** | Only apps with CLI/API | Any visual app, but error-prone | **Any app or webpage, no limits** |
| **Speed** | Fast (if CLI exists) | Slow (screenshot + model per action) | **Instant replay, no model calls** |
| **Token Cost** | Medium | High (vision model per step) | **Zero during replay** |
| **Setup Cost** | Need CLI per app | Need visual grounding model | **Just do the task once** |
| **Reliability** | High (if CLI is correct) | Low (UI changes break it) | **High (Accessibility API targeting)** |

### Key Advantages

1. **Human operation = ground truth accuracy.** You record real actions on real apps. No model hallucination or misidentification.
2. **Any app, any webpage, no restrictions.** If you can click it, you can skill it — native apps, web apps, Electron apps, anything.
3. **Fast and token-free execution.** Replay is pure automation — no LLM calls, no screenshots, no vision model. Executes in seconds.

---

## ⚙️ How It Works

### Core Pipeline

```
┌─────────────┐     ┌──────────────────┐     ┌─────────────────┐     ┌──────────────┐
│   Record     │────▶│  Accessibility   │────▶│   Synthesize    │────▶│    Replay     │
│  (pynput)    │     │  Tree Capture    │     │  (Claude LLM)   │     │  (pyautogui)  │
│              │     │  (pyobjc AX API) │     │                 │     │              │
│ Mouse clicks │     │ Element roles    │     │ Parameterize    │     │ AX targeting  │
│ Keystrokes   │     │ Titles, IDs      │     │ Clean steps     │     │ Smart waits   │
│ Scrolls      │     │ App context      │     │ Wait strategy   │     │ Vision backup │
│ Screenshots  │     │ Window info      │     │ JSON skill      │     │              │
└─────────────┘     └──────────────────┘     └─────────────────┘     └──────────────┘
```

### Step 1: Record — Capture What You Do

The **Recorder** (`pynput`) captures all user interactions:
- **Mouse**: clicks, double-clicks, right-clicks, scrolls, positions
- **Keyboard**: typed text (coalesced), special keys, hotkeys (Cmd+C, etc.)
- **Context**: for every action, we query the **macOS Accessibility API** (`pyobjc`) to capture:
  - **Focused application** name and PID
  - **Window title** of the active window
  - **Element under cursor**: AX role (e.g., `AXButton`, `AXTextField`, `AXLink`), title, identifier, value
  - **Screenshot** at the moment of interaction

This is the key insight: **we don't just record coordinates — we record the semantic identity of every UI element** via the Accessibility Tree.

### Step 2: Synthesize — LLM Converts Recording to Skill

The raw recording is sent to **Claude**, which:
- Understands the user's intent from the action sequence + screenshots
- **Summarizes the operation flow** and removes redundant actions (hesitation clicks, undo-redo sequences, accidental operations)
- Identifies which concrete values (email addresses, names, paper titles) should become **parameters** (`{{recipient_email}}`, `{{paper_name}}`)
- Converts raw coordinates into **Accessibility-based targeting** (role + title + identifier)
- Adds intelligent **wait strategies** (wait for app to launch, wait for UI element to appear)
- Outputs a clean, parameterized **JSON skill** file

### Step 3: Replay — Execute Precisely and Fast

The **Player** executes each step with a **multi-layer targeting strategy**:

1. **Accessibility API targeting** (primary): Queries the live Accessibility Tree to find elements by role/title/identifier — adapts to window position changes automatically
2. **DOM targeting** (for web elements): Searches browser AX tree by link text or URL pattern
3. **Vision fallback** (backup): If AX fails, takes a screenshot and uses a vision model (ShowUI-2B) to locate the element
4. **Recorded coordinates** (last resort): Falls back to the original screen position

This multi-layer targeting makes skills **robust across window moves, resolution changes, and minor UI updates**.

### The Accessibility Tree: Our Secret Weapon

Unlike GUI agents that rely on pixel-level screenshot interpretation, we leverage the **macOS Accessibility API** — the same interface used by screen readers. Every UI element on screen has structured metadata:

```
AXApplication "TencentMeeting"
  └─ AXWindow "TencentMeeting"
       ├─ AXButton "Start meeting"
       ├─ AXButton "PC Audio" (identifier: "...op_btn")
       └─ AXButton "Copy ID and Link"
```

This gives us **semantic, structured, resolution-independent** element identification — no computer vision needed for element location during replay.

---

## 🎬 Demos

### Demo 1: Download Paper from arXiv

**Task**: Search for a paper on arXiv and download the PDF.

```bash
skill play download-arxiv-paper -p paper_title=GHPO
```

<p align="center">
  <img src="demo/download-arxiv-paper.gif" alt="Download arXiv paper demo" width="800">
</p>

> The skill opens Chrome, navigates to arXiv, searches for the paper, and downloads the PDF — all in seconds, with zero model calls during execution.

---

### Demo 2: Create Tencent Meeting & Send Email Invite

**Task**: Create a new Tencent Meeting, copy the meeting link, and send it via email to a specified recipient.

```bash
skill play create-tencent-meeting-and-email-link \
  -p recipient_email=tom@gmail.com \
  -p recipient_name=Jack \
  -p subject="meeting link" \
  -p sender_name=Tom
```

<p align="center">
  <img src="demo/create-tencent-meeting-and-email-link.gif" alt="Create Tencent Meeting and send email demo" width="800">
</p>

> This is a **multi-app workflow** — the skill operates across Tencent Meeting and the email client, switching between them automatically. Parameters like recipient email, name, and subject are filled in dynamically.

---

## 🚀 Quick Start

### Prerequisites

- **macOS** (uses macOS Accessibility API via `pyobjc`)
- **Python 3.10+**
- **Accessibility permissions** granted to your terminal (System Settings → Privacy & Security → Accessibility)
- **Anthropic API key** (for the synthesis step only)

### Install

```bash
git clone https://github.com/user/Skill-Your-Operations.git
cd Skill-Your-Operations
pip install -e .
```

Set your API key:
```bash
export ANTHROPIC_API_KEY=sk-your-key-here
```

### Record a Skill

```bash
# Option 1: Natural language task description — Claude auto-generates skill name and parameters
skill demo "download a paper from arxiv called CoVe"

# Option 2: Named recording with explicit skill name
skill record -n download-paper -d "Download a paper from arXiv"
```

Perform your task. Press **Esc** or **Ctrl+C** to stop recording. Claude will automatically synthesize the recording into a parameterized skill.

### Replay a Skill

```bash
# List available skills
skill list

# Show skill details (steps, parameters, preconditions)
skill show download-arxiv-paper

# Play with parameters
skill play download-arxiv-paper -p paper_title="Attention Is All You Need"
```

---

## 📂 Project Structure

```
Skill-Your-Operations/
├── skill_anything/
│   ├── cli.py                    # CLI entry point (record, play, list, show, delete, demo)
│   ├── core/
│   │   ├── types.py              # Data models (Skill, SkillStep, SkillParam, RecordedAction)
│   │   ├── recorder.py           # Event recorder (pynput + AX context capture)
│   │   ├── player.py             # Skill executor (pyautogui + multi-layer targeting)
│   │   └── screenshot.py         # Screenshot capture utility
│   ├── accessibility/
│   │   └── ax_bridge.py          # macOS Accessibility API bridge (pyobjc)
│   ├── synthesizer/
│   │   └── skill_generator.py    # LLM-based recording → skill synthesis (Claude API)
│   └── store/
│       └── skill_store.py        # Skill persistence (JSON files)
├── skills/                       # Saved skill JSON files
├── demo/                         # Demo GIFs and videos
│   ├── download-arxiv-paper.gif
│   └── create-tencent-meeting-and-email-link.gif
├── pyproject.toml
└── README.md
```

---

## 🛠️ CLI Commands

| Command | Description |
|---------|-------------|
| `skill record -n <name>` | Record a new skill with a given name |
| `skill demo "<task>"` | Record with natural language task description (Claude auto-names and parameterizes) |
| `skill play <name> -p key=value` | Replay a saved skill with parameters |
| `skill list` | List all saved skills |
| `skill show <name>` | Show details of a skill (steps, parameters, preconditions) |
| `skill delete <name>` | Delete a saved skill |
| `skill synthesize <session.json>` | Re-synthesize a raw recording into a skill |

---

## 🔧 Configuration

| Environment Variable | Description | Default |
|---------------------|-------------|---------|
| `ANTHROPIC_API_KEY` | Anthropic API key (for synthesis) | *(required for synthesis)* |
| `ANTHROPIC_BASE_URL` | Custom API base URL | `https://api.anthropic.com` |
| `SHOWUI_SERVER` | ShowUI-2B vision server URL (optional fallback) | `http://localhost:8100` |
| `SKILL_ANYTHING_DISABLE_VISION` | Disable vision fallback during replay | `false` |
| `SKILL_ANYTHING_DISABLE_FAILSAFE` | Disable PyAutoGUI corner fail-safe | `false` |

---

## 🗺️ Roadmap

- [ ] Linux support (AT-SPI accessibility API)
- [ ] Windows support (UI Automation API)
- [ ] Conditional branching in skills (if element exists → do X, else → do Y)
- [ ] Skill composition (chain multiple skills together)
- [ ] Community skill sharing marketplace
- [ ] Browser extension for richer web element capture

---

## 📄 License

MIT License — free to use, modify, and distribute.

---

<div align="center">

**Skill Your Operations** — *Do it once. Replay forever.*

<sub>Record human operations → Synthesize parameterized skills → Replay instantly without AI</sub>

</div>
