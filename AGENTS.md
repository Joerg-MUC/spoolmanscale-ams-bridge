# Agent guide

Rules for coding agents working in this repository.

## Changes

- Change only what the task needs, and keep the existing style
- Run the tests before handing off. If you did not check something, tell the human you hand off to
- Ask a human before anything that acts on real hardware (printers, scales), and say what it will do. Prefer read-only checks
- Code comments are in English

## Commits

No tool attribution in commit messages, code, comments or files. No `Co-Authored-By` line for an agent.

## Issues, pull requests and comments

An agent posts nothing on its own. Show the exact text to a human first, and post it only after the human approved that text. A change to the text needs a new approval.

Every pull request description, issue and comment ends with a one-line footer naming the tool and model, with the prompt used in a `<details>` block below it. The footer replaces any footer the tool adds by default:

````markdown
🤖 Generated with [Claude Code](https://claude.com/claude-code) and MODEL_NAME

<details>
<summary>Prompt</summary>

```text
PROMPT
```

</details>
````

## Writing style

Plain and specific. No hype words, exclamation marks or emoji (except in the footer). Sentence case, short headings without a trailing period. State only facts you have checked. Put code names in backticks.

## Secrets

Never put tokens, passwords, keys, private addresses or personal data in code, comments, issues, pull request text or the prompt block. Replace each one with `[redacted]`.
