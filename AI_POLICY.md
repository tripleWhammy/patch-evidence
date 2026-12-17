# AI policy

AI tools are welcome in patch-evidence. These rules apply to every contribution that used one.

## Disclosure

Say which tools you used, and roughly how much of the change they wrote, in the "AI assistance"
section of the pull request template.

An `Assisted-by: <tool>:<model>` trailer on the commit is recommended, not required. A
`Co-Authored-By` trailer is for people, not tools.

## A human owns the change

The person who opens the pull request has read and understood every line, and can explain it
without the tool. Replies to reviewers come from that person.

## Limits

- Each contributor has at most one AI-assisted PR open at a time.
- No AI-generated media.

## Agents

Coding agents follow [CONTRIBUTING.md](CONTRIBUTING.md) and run its checks before they propose a
change. An agent never adds a line that speaks for a person, such as `Signed-off-by`.

## Sources

This policy draws on:

- [Ghostty's AI policy](https://github.com/ghostty-org/ghostty/blob/main/AI_POLICY.md)
- [PyTorch's AI policy](https://github.com/pytorch/pytorch/blob/main/AI_POLICY.md)
- [Docker Compose's AI policy](https://github.com/docker/compose/blob/main/AI_POLICY.md)
- [Linux Foundation generative AI guidance](https://www.linuxfoundation.org/legal/generative-ai)
