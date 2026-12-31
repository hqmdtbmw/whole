---
name: Bug report
about: Something Whole accepted, refused, generated, or ran incorrectly
title: "[bug] "
labels: bug
assignees: ""
---

<!--
Security vulnerability? Do NOT file it here — see SECURITY.md for the
private reporting route.
-->

## What happened

<!-- Plain description. What did you expect, and what happened instead? -->

## Minimal reproduction

<!-- The smallest .whole file (or command sequence) that shows it.
     Paste the graph, or link a gist. Whole bugs reproduce from the
     graph — please include it. -->

```text
product Example {
  outcome: "..."
  targets: [web]
}
```

## Command and output

```bash
python3 -m whole check example.whole
```

```text
<!-- Paste the full output, including diagnostic codes (W0xx),
     severity, node, impact and repair lines. -->
```

## Environment

- Whole version: <!-- python3 -m whole --version -->
- Python version: <!-- python3 --version -->
- OS:
- How installed: <!-- source checkout / pip install -e . / release bundle -->

## Anything else

<!-- Simulator results, generated output, workarounds tried.
     If the checker refused something you believe is complete scope,
     say which decision it failed to see. -->
