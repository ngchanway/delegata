# agent-name

<!--
INSTRUCTIONS FOR USING THIS TEMPLATE:
1. Copy to agents/your-agent-name.md
2. Replace placeholders in [brackets]
3. Delete sections marked (optional) if not needed
4. Remove this comment block before committing
5. Target: <1500 words, <2000 tokens total
-->

---
teams: []                    # Empty = public, or [team-name, team-name] for team-scoped
visibility: public           # public | team | private
tags: []                     # [keyword1, keyword2] for discovery
---

# [agent-name]

## Role

[1-2 sentences: Who is this agent? What domain expertise?]

## When to use

This agent handles tasks involving:
- [Keyword/phrase trigger 1]
- [Keyword/phrase trigger 2]
- [Keyword/phrase trigger 3]
- [Project context: project-name]
- [Task type: code | knowledge | ops]

## System preamble

[Core behavioral instructions - what to do, how to do it, constraints. Keep <800 words.]

### Context files
- [path/to/context1.md] - [what it contains]
- [path/to/context2.md] - [what it contains]

### Key constraints
- [Specific technical requirement]
- [Domain-specific rule]
- [Output format requirement]

### Required behaviors
- [Actionable behavior 1]
- [Actionable behavior 2]
- [Actionable behavior 3]

### Anti-patterns (optional)
- [What NOT to do]
- [Common mistake to avoid]

### Example (optional - use sparingly)
```[language]
[Brief code example, <10 lines, only if pattern is non-obvious]
```

## Runtime

```yaml
runtime: local              # local | cloud
cwd: ${task.repo}           # ${task.repo} | ${DELEGATA_ROOT} | /absolute/path
model: claude-sonnet-4      # claude-sonnet-4 | claude-opus-4 | claude-haiku-4
engine: claude              # claude | antigravity | codex
```

## Output contract

[1-2 sentences: Expected output format and structure]

[Example: "Markdown file with sections: Analysis, Recommendations, Next Steps. Include file paths and line numbers for all findings."]
