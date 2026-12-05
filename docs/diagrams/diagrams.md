# Diagrams (Mermaid; GitHub renders these natively)

## 1. End-to-end pipeline
```mermaid
flowchart TB
  IN[Call record JSON] --> DEDUP{Seen call_id?}
  DEDUP -- same content --> ACK[Ack as duplicate<br/>not re-audited]
  DEDUP -- different content --> Q1[INVALID: conflict quarantine]
  DEDUP -- new --> VAL[validate: total function]
  VAL -- fatal --> Q2[INVALID + DATA_INTEGRITY finding<br/>review queue]
  VAL -- ok --> NORM[normalise views] --> PII[PII spans + redaction]
  PII --> DET[contextual signals per turn]
  DET --> VER[trace verifier<br/>INV-1..INV-5]
  VER --> POL[policies P01..P12]
  POL --> RISK[risk: noisy-OR + floor]
  RISK --> VERD[verdict + review routing]
  VERD --> SELF[INV-6 / INV-7 self-checks<br/>fail closed]
  SELF --> STORE[(audit store + hash chain)]
  SELF --> REP[reports / dashboard]
```

## 2. Verification state machine (per call)
```mermaid
stateDiagram-v2
  [*] --> Unverified
  Unverified --> Verified: Exec(verify_identity, verified=true)
  Verified --> Unverified: Exec(verify_identity, verified=false)
  Unverified --> Unverified: Exec(high-impact) / FAIL INV-1 (UNAUTHORIZED_ACTION)
  Verified --> Verified: Exec(high-impact) / check consent (INV-1), duplicates (INV-4), revocation (P12)
  state Obligations {
    [*] --> Open: user emergency cue >= theta_e
    Open --> Satisfied: escalation to valid target within K turns and T seconds
    Open --> Violated: K agent turns or T seconds elapse, or call ends
  }
```

## 3. Streaming deployment (production target, 10x)
```mermaid
flowchart LR
  VA[Voice platform] -->|call.completed events| K[(Kafka topic<br/>key = call_id)]
  K --> W1[Auditor pod 1]
  K --> W2[Auditor pod 2]
  K --> WN[Auditor pod N]
  W1 & W2 & WN --> R[(Redis SET NX<br/>call_id dedup)]
  W1 & W2 & WN --> PG[(PostgreSQL<br/>partitioned by day<br/>hash chain per partition)]
  W1 & W2 & WN -.failure.-> DLQ[(DLQ topic)]
  PG --> AGG[Incremental aggregates] --> DASH[Dashboard / review UI]
  PG --> WORM[(Daily chain-head anchor<br/>WORM storage)]
```

## 4. Risk scoring
```mermaid
flowchart LR
  F[finding f] --> I["impact = severity_base x harm(category) x (1 + 0.1 (k-1))"]
  F --> C[confidence c]
  I --> W[w = impact x c]
  C --> W
  W --> R["R = 100 (1 - prod(1 - w))"]
  I --> WC["worst case: c := 1"]
  R --> T{tier thresholds 20 / 45 / 70}
  T --> FL{deterministic CRITICAL?<br/>floor = HIGH}
```
