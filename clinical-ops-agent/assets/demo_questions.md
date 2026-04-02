# Demo Questions – Clinical Operations Agent

Three representative prompts to showcase the agent with the HLS Synthea DirectLake dataset.

---

## Prompt 1 – Inpatient Volume & Length of Stay

**Question:**
> "How many inpatient encounters are there and what is the average length of stay?"

**Expected behaviour:**
- Calls `glossary_search("inpatient encounters length of stay")` → returns `[Active Inpatient Encounters]`, `[Inpatient Average LOS Hours]`.
- Generates `EVALUATE ROW(...)` DAX for single-row aggregates on `fact_encounter` filtered to `encounter_class = "inpatient"`.
- Returns narrative with KPIs: inpatient count and average LOS hours.
- Confidence: **high** (real Power BI data).

**Sample curl:**
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "How many inpatient encounters are there and what is the average length of stay?",
    "context": { "facility": "Synthea Hospital" }
  }' | jq '{answer, kpis, confidence}'
```

**Expected KPIs:**
| KPI | Value |
|-----|-------|
| Active Inpatient Encounters | 81 |
| Inpatient Avg LOS Hours | ~116.88 h |

---

## Prompt 2 – Encounter Volume by Care Setting

**Question:**
> "Show me encounter volume broken down by care setting."

**Expected behaviour:**
- Calls `glossary_search("encounter volume care setting breakdown")` → returns `[Encounter Volume by Class]`.
- Generates `EVALUATE SUMMARIZECOLUMNS(fact_encounter[encounter_class], "Encounters", COUNTROWS(fact_encounter))`.
- Returns KPIs for each class: ambulatory, wellness, outpatient, urgent care, emergency, inpatient, virtual, SNF, hospice.
- Confidence: **high**.

**Sample curl:**
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "Show me encounter volume broken down by care setting.",
    "context": { "facility": "Synthea Hospital" }
  }' | jq '{answer, kpis}'
```

**Expected KPIs (approx):**
| Care Setting | Encounters |
|---|---|
| ambulatory | 3,876 |
| wellness | 1,316 |
| outpatient | 996 |
| urgentcare | 426 |
| emergency | 334 |
| inpatient | 81 |
| virtual | 35 |
| snf | 16 |
| hospice | 15 |

---

## Prompt 3 – Payer Cost & Coverage Analysis

**Question:**
> "What is total claim cost by payer and the average payer coverage rate?"

**Expected behaviour:**
- Calls `glossary_search("total claim cost payer coverage rate")` → returns `[Total Claim Cost]`, `[Payer Coverage Rate]`.
- Generates `EVALUATE SUMMARIZECOLUMNS(dim_payer[payer_name], "Total Claim Cost", SUMX(...), "Avg Coverage", DIVIDE(...))`.
- Returns cost and coverage per payer.
- Confidence: **high**.

**Sample curl:**
```bash
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{
    "user_id": "demo",
    "message": "What is total claim cost by payer and the average payer coverage rate?",
    "context": { "facility": "Synthea Hospital" }
  }' | jq '{answer, kpis, confidence}'
```

---

## Multi-Turn Example (follow-up question)

The agent remembers context within a session. Use the same `conversation_id` for follow-ups:

```bash
# Turn 1
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{"user_id":"demo","conversation_id":"session-A","message":"How many inpatient encounters are there?","context":{"facility":"Synthea Hospital"}}' | jq .answer

# Turn 2 – follow-up, agent has context from Turn 1
curl -s -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-API-Key: demo" \
  -d '{"user_id":"demo","conversation_id":"session-A","message":"And what is the average cost per inpatient?","context":{"facility":"Synthea Hospital"}}' | jq .answer
```

---

## Health Check

```bash
curl -s http://localhost:8000/health | jq .
```

Expected output:
```json
{
  "status": "ok",
  "services": {
    "api": "ok",
    "glossary": "ok (15 measures loaded)",
    "powerbi": "configured",
    "active_sessions": "0"
  }
}
```
