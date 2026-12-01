# CodeGraph: optional local code navigation

Start with the client's file search and short excerpts. Trial CodeGraph for questions such as “what calls this firmware interface?” or “which targets must be rebuilt?” An index adds maintenance and returned context; it need not help on a documentation-only change.

1. Review the [upstream installer and supported clients](https://github.com/colbymchenry/codegraph). Obtain approval before installing a binary or adding MCP tools to a profile.
2. Check `codegraph --version` in the intended environment. With explicit workspace approval, run `codegraph init` in the source repository; it writes `.codegraph/`. Do not commit the index. Do not run broad editor auto-configuration without reviewing its targets.
3. Compare one caller/impact query against a targeted source search. Verify cited symbols, elapsed time, retries and useful evidence before enabling the integration for the team. No agent needs extra permissions for the default setup.