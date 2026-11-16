# ADR-009: Repository analysis without RAG

**Status:** accepted

## Decision
The Repository Analysis agent and the code tools use exact methods: ripgrep search, a Python AST index (symbols,
definitions, references, imports), an import graph, a map from modules to the tests that import them and git
history. A deterministic ranking of candidate files (IDF-weighted matches of the issue's words in paths, symbols and
content, HTTP routes named in the issue, identifiers in backticks) and the tests related to each file are given to
the agent as a starting point it may overrule.

## Alternatives
Embeddings and a vector database: approximate, another service to run, and harder to explain when a file is missed.

## Consequences
Localization is measured (recall@5 of the files the reference fix touches) and the misses are explainable. Large
monorepos would need an index service; the interface (`search_code`, `find_symbol`, `find_references`,
`rank_files`) stays the same.
