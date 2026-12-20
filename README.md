# Kimi Launcher

Start an OpenCode session with Kimi K3 through OpenRouter in your current directory.
The launcher selects the first available provider with tool support, pins it for
the session, and checks the provider reported by the response stream.

## Setup

Install Python 3.9 or newer, Node.js, and npm. From this checkout, run

```sh
npm ci
python3 kimi.py --help
```

Set `OPENROUTER_API_KEY` in your shell using your preferred secret manager.
If the variable is empty, the launcher also checks `~/agent-landmines/.env`.
Run `python3 kimi.py --check` to verify your key and provider availability
without generating text.

## Usage

From the project you want to work on, run one of these commands. Adjust the
path if you cloned this repository somewhere other than `~/kimi-launcher`.

```sh
python3 ~/kimi-launcher/kimi.py
python3 ~/kimi-launcher/kimi.py "Summarize this project"
python3 ~/kimi-launcher/kimi.py --continue
```

The launcher looks for OpenCode in its own `node_modules/.bin` directory.
Keep the script together with its installed dependencies. Direct execution
uses Homebrew Python at `/opt/homebrew/bin/python3`. The commands above use
the Python interpreter on your PATH.
