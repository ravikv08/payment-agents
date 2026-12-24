# Curated ontology vs NVIDIA Auto Ontology

Measured 2026-12-24 on synthetic data. **Decision: the curated ontology stays the default.** NVIDIA's is available with
`FINAGENT_ONTOLOGY=nvidia`, which changes only the context the planner reads. The knowledge graph, tools and grants always come
from the curated ontology.

## What was generated

[NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology) (commit in `finagent/ontology/nvidia_auto.json`) read 19 business
tables and produced 19 concepts, 135 column meanings and 20 joins. It took about 9 minutes, 108 chat calls (104k tokens in, 54k
out) and 105 embedding calls. It ran on the workspace's `gpt-oss-120b` and `gte-large-en`, not NVIDIA's default Nemotron models,
so this is not a measurement of its best configuration.

## Result

The same model (`gpt-oss-120b`) wrote SQL for 24 questions, 3 times each, with different context. An answer counts only if its
rows match the reference SQL.

| Context added to the table schema | Correct of 72 | Each run, of 24 | Plain questions, of 36 | House-rule questions, of 36 | Prompt tokens |
|---|---|---|---|---|---|
| Nothing | 45 (63%) | 15, 15, 15 | 29 | 16 | 1,002 |
| NVIDIA Auto Ontology | 49 (68%) | 16, 16, 17 | 33 | 16 | 5,440 |
| Curated ontology | 54 (75%) | 18, 18, 18 | 36 | 18 | 1,811 |
| Curated ontology + metric definitions | 69 (96%) | 23, 23, 23 | 36 | 33 | 2,137 |

- The biggest gain comes from written metric definitions (what counts as late, card attempts only, chargeback denominator). No tool
  can read those from tables.
- Auto Ontology found joins and useful value hints such as `bank_rail`, at three times the prompt size of the curated ontology.
- Its generated text needs review: for example it did not connect "payee" with `sender_id`.

## Limits

- Small and builder-written. Two of the 24 questions turn on "payee", a synonym the curated ontology lists; without them the
  curated and generated ontologies are 48 and 49 of 66, which is a tie.
- The metric-definitions row is favoured: the reference SQL follows those definitions.
- This is the second full run. The first left "last 7 days" ambiguous and scored too loosely; both were fixed for every context.
  The order was the same (40, 46, 54 and 61 of 72).
- It measures SQL writing, an offline experiment. No agent gets model-written SQL. The effect on Claude's planning is unmeasured.

## Safety

- The generated text is untrusted. One synthetic merchant name is a planted prompt injection, so the text is sanitized on import and
  on load. None reached this export.
- Auto Ontology's processes never got the Databricks token. They used a local proxy that allows two model endpoints.
- It was not given the ground-truth labels.

## Run it

```
AO_SRC=/path/to/auto-ontology make ontology-build   # Docker, uv, psql; regenerates nvidia_auto.json
make ontology-compare                               # about 10 minutes at this workspace's rate limits
```
`build.sh` packages the steps that produced the stored file; it has not been run end to end as one script.
