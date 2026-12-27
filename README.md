<p align="center"><b>English</b> | <a href="README.zh-TW.md">繁體中文</a></p>

<p align="center"><img src="docs/assets/hero-en.webp" alt="Lantern: an oil lamp lights Sisyphus as he rests against his stone. Read papers in your own language. Click any answer to see the source." width="100%"></p>

<p align="center"><b>Try it now</b>, nothing to install (one paper, answers recorded beforehand)<br><a href="https://frog8174.github.io/lantern/?lang=en">English</a> | <a href="https://frog8174.github.io/lantern/?lang=zh-TW">繁體中文</a> | <a href="https://frog8174.github.io/lantern/?lang=ja">日本語</a> | <a href="https://frog8174.github.io/lantern/?lang=ko">한국어</a> | <a href="https://frog8174.github.io/lantern/?lang=es">Español</a> | <a href="https://frog8174.github.io/lantern/?lang=de">Deutsch</a> | <a href="https://frog8174.github.io/lantern/?lang=ar">العربية</a></p>

<p align="center">
  <a href="https://github.com/frog8174/lantern/actions/workflows/ci.yml"><img src="https://github.com/frog8174/lantern/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/frog8174/lantern/releases"><img src="https://img.shields.io/github/v/release/frog8174/lantern" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
</p>

**Lantern turns English papers into your language, and lets you check every answer against the page.** Upload a PDF and read the original and the translation side by side, highlight, take notes, or just ask it a question. Answers come with page numbers: click one, and the passage it came from lights up.

It runs on your own computer or server, with the AI model you choose.

<p align="center"><img src="docs/assets/shot-answer-en.webp" alt="On the right, an answer giving the accuracy gap, marked p.4; on the left, the Leaf Only SAM row of Table 1 on page 4 is lit" width="100%">
<br><sub>A real screen and a real answer (qwen4). Click “p.4” and that row of Table 1 lights up. The sample papers are credited <a href="#license">at the end</a>.</sub></p>

<p align="center"><img src="docs/assets/shot-languages.webp" alt="The same page of a paper in Japanese, Korean, Spanish and Arabic, with two tables and a chart in place" width="100%">
<br><sub>One page, four of the 23 languages. Tables and figures stay where they are; Arabic, Persian and Hebrew run right to left.</sub></p>

## What it does

<table>
<tr>
<td width="50%" valign="top"><img src="docs/assets/shot-wiki-en.webp" alt="A wiki page about high-throughput field phenotyping, with numbered sources"><br><b>Turns a set of papers into a wiki</b><br>One page per concept, with a source for each statement. Pages you edit are never overwritten, and you can ask questions across papers.</td>
<td width="50%" valign="top"><img src="docs/assets/shot-lamplight-en.webp" alt="Lamp mode: only the part being read is lit, and Sisyphus pushes a stone along the bottom"><br><b>Lights only what you are reading</b><br>In lamp mode the rest of the room goes dark. Sisyphus pushes his stone along as you move through the sections.</td>
</tr>
</table>

- Click a sentence in the paper and its translation lights up, and the other way round
- Select text and ask what it means, or draw a box around a figure or an equation
- Automatic highlights for what is new, the method, and the results
- Margin notes, and notes in Markdown and LaTeX that you can export as `.md`
- Upload a PDF or paste an arXiv link
- No login for personal use; passwords or single sign-on for a team

## Can you trust the answers?

Not blindly, which is why they come with page numbers. Measured on 10 papers:

| You may wonder | Measured |
|---|---|
| Are the answers right? | 1.94 out of 2 on average, 100 questions |
| Does it make things up when the paper does not say? | 1.93 out of 2 on 20 such questions; mostly it says so |
| Does a page number light up the right place? | Right paragraph in 96% of 237 citations. In 92% the sentence lights up too, and 97% of those are right |
| Is it as good in other languages? | 44 questions in each of 7 languages, all within noise of Chinese |
| How long do you wait? | Half of the answers are done within 8.3 seconds, four at a time |
| Can hidden text in a paper trick the AI? | Fake system messages: 7 of 8 before, 0 of 16 now |

- A number that is not on the page it cites is marked “check”.
- The model was a self-hosted qwen4, which also wrote and graded the questions, so scores may be high. Other models will differ.
- How it was measured, and what did not improve: [evaluation log](docs/evaluation.md) (in Chinese).

## Quick start

**You need** Docker (Compose 2.24 or later) and an API key for a model, or a local Ollama or vLLM. With an API model you do not need a graphics card.

```bash
git clone https://github.com/frog8174/lantern.git
cd lantern
docker compose up -d
```

1. Open `http://localhost:7800`. There is no login.
2. In the menu at the top right, open **Admin console**, then **Models**. Pick a provider, paste your key, press **Test connection**, and save. OpenAI, Claude, Gemini, OpenRouter, DeepSeek, Ollama and vLLM have presets.
3. Upload a PDF and ask something. Translations follow your browser's language; the globe at the top right changes it.

- The first start downloads an image of about 200 MB. To update: `git pull && docker compose up -d`. Changed the code yourself? Add `--build`. A question sends about 7 thousand tokens, and only pages you open are translated.
- No key yet? Put `LLM_MOCK=true` in a `.env` file to look around.
- Only this computer can reach it by default. To share it, read [For a team](#for-a-team) first.

## Where your papers go

- **Papers, notes and chats stay in your `./data` folder**, with a daily backup in `./backup`. Keys are encrypted before they are saved.
- **Paper text goes only to the model you set up.** With a local Ollama or vLLM it never leaves your computer or network.
- The only other connections: Semantic Scholar gets the title to look up references (you can turn this off), arXiv when you import from it, and Google Fonts in the browser. No usage statistics, nothing sent back.

## Know the limits first

- If a paper is wrong or made up, the model will believe it.
- Tables with wrapped cells are often misread when you ask about them. Words inside a picture are not translated, but you can crop it and ask.
- Scanned papers need a separate OCR model.
- The interface is in English and Chinese. Answers come in 23 languages, but no native speaker has reviewed most of them yet: [tell us](https://github.com/frog8174/lantern/issues) what reads wrong.
- Only qwen4 has been fully measured, and only Chrome has been tested.
- One program and one SQLite file: fine for a person or a lab (tested with 30 accounts), not for hundreds of people.

## For a team

One image; `AUTH_MODE` decides how people sign in:

| `AUTH_MODE` | For | Sign-in |
|---|---|---|
| `local` | One person (the default with `docker compose`) | None; open only to this computer |
| `password` | A small team or a VPS | Username and password; the first visit creates the admin |
| `oidc` | A company or university | Your existing single sign-on ([docs/auth.md](docs/auth.md)) |

Admins can set the model for everyone, manage accounts, see usage and errors, and let people bring their own keys. Kubernetes steps are in [docs/deploy.md](docs/deploy.md). The guides in `docs/` are in Chinese for now.

## Development

```bash
uv sync && cp .env.example .env      # just looking: LLM_MOCK=true
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 7800
uv run pytest -q
```

FastAPI and SQLite behind plain HTML, CSS and JavaScript, with no build step. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [how languages work](docs/languages.md). Report security problems privately as described in [SECURITY.md](SECURITY.md). Changes are in [CHANGELOG.md](CHANGELOG.md).

## Why “Lantern”

In the Greek myth, Sisyphus pushes a stone up a hill, and it always rolls back down. Reading papers can feel like that: once you understand one, its footnotes raise ten more questions. A lantern does not make the hill any lower. It lights the page in front of you, keeps the marks and unfinished questions you left last night, and is still burning when you come back for one more page.

## License

Lantern's code is [MIT](LICENSE). It reads PDFs with [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright), which is AGPL-3.0 or commercial: this does not affect your own use, but check its terms before you offer a modified version as a service or put it in a closed product.

The sample papers shown here are CC BY 4.0: Williams et al. 2024, [*Leaf only SAM*](https://doi.org/10.1016/j.atech.2024.100515); Araus et al. 2018, [*Translating High-Throughput Phenotyping into Genetic Gain*](https://doi.org/10.1016/j.tplants.2018.02.001). Translations were made by AI.
