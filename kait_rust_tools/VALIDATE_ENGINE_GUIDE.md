# Validate Engine Guide

> 작성 기준: 2026-04-20 KST
> 목적: `validate` Rust 도구를 처음 보는 사람/AI가 구조를 이해하고, 회귀 없이 이어받아 확장하기 위한 handoff 문서.

---

## 1. 한 줄 정의

`validate`는 KAIT의 **invariant-driven verification / refactor governance preview engine**이다.

- 입력: 파일 target 중심의 낮은 엔트로피 JSON
- 처리: Rust CLI가 invariant들을 병렬 평가하고 dominant blocker를 결정
- 출력: `validate.result.v0` JSON
- 통합: KAIT Python runtime이 UTCP `cli` provider로 `kait-validate` 실행 파일을 subprocess 호출

중요: `validate`는 Rust 서버/daemon이 아니다. 컴파일된 `kait-validate.exe`를 Python이 필요할 때 실행한다.

---

## 2. 현재 owner / 위치

### Rust workspace

```text
kait_rust_tools/
├─ Cargo.toml
├─ rust-toolchain.toml
├─ manifests/
│  └─ validate_owner_map.v0.json
├─ DEPLOYMENT.md
├─ install-local.ps1
├─ VALIDATE_ENGINE_GUIDE.md
├─ fixtures/
└─ crates/
   ├─ validate-cli/
   ├─ validate-core/
   ├─ validate-invariants/
   │  ├─ build.rs
   │  └─ src/
   │     ├─ analysis.rs
   │     ├─ owner_map.rs
   │     ├─ python_analysis.rs
   │     ├─ rust_analysis.rs
   │     └─ script_analysis.rs
   └─ validate-schema/
```

### KAIT UTCP manual

```text
kait_os_main/utcp/categories/ai_os_runtime/engineering/validate.json
```

### KAIT runtime execution seam

```text
ToolExecutorService.execute_tool_by_name("validate", ...)
  -> UTCP manual lookup
  -> CLIHandler
  -> subprocess kait-validate
  -> stdin JSON / stdout JSON
```

### Architecture doc owner

- L0 owns UTCP manual storage/spec shape.
- L1 owns local tool execution / CLI handler behavior.
- External CLI integration pattern is documented in:

```text
KAIT DOCS/0. 아키텍처/L1_그래프_프로세싱.md
```

---

## 3. Why this exists

기존 lint/test/tooling은 보통 다음 중 하나에 그친다.

- syntax only
- pass/fail only
- 사람이 해석해야 하는 raw diagnostics
- 수정 방향을 주지 않는 결과

`validate`의 목표는 다르다.

```text
증거 수집 -> invariant 판정 -> dominant blocker 선정 -> 다음 gate preview -> edit proposal -> dry-run/apply preview artifact
```

즉 AI가 “뭘 고쳐야 하지?”를 감으로 추론하지 않게 하고, 도구 결과 자체가 다음 구조 행동을 유도하게 만든다.

---

## 4. Public input contract

현재 public input은 의도적으로 작다.

```json
{
  "target": "path/to/file",
  "include_previews": false
}
```

### `target`

- 현재는 **file target만 지원**한다.
- directory-wide validation은 아직 구현하지 않았다.
- 상대 경로는 `kait-validate` 실행 시점의 current working tree 기준이다.
- 분석용 effective repo root는 target ancestor에서 `pyproject.toml`, `package.json`, `tsconfig.json`, `Cargo.toml`, `.git` 중 가장 가까운 project marker를 찾아 자동으로 좁힌다. marker가 없으면 current working tree를 유지한다. 이 규칙은 nested project fixture가 상위 KAIT root scan에 오염되어 false pass/slow path로 빠지는 것을 막기 위한 CLI-level default이며, `RunRequest.repo_root`를 명시한 core/golden 테스트 의미는 그대로 유지한다.

### `include_previews`

- 기본값: `false`
- non-blocked run에서 preview payload를 받고 싶을 때만 `true`
- blocked run은 기본적으로 preview를 포함한다.

### 제거된 public knobs

아래 필드는 public contract에서 제거했다.

- `mode`
- `profile`
- `hint_window_ms`
- `analysis_budget_ms`
- `max_parallelism`

이유: 구현이 실제로 보장하지 않는 제어권을 공개하면 AI가 없는 기능을 있다고 착각한다.

CLI input은 `#[serde(deny_unknown_fields)]`라서 미지원 필드를 넣으면 거부된다.

---

## 5. Result contract: `validate.result.v0`

대표 필드:

```text
schema_version
status
target
campaign_state
dominant_blocker
passed_gates
next_gate_previews
pressure_map
allowed_actions
blocked_actions
plan_preview
apply_preview
proof_obligations
operator_stimulus
rerun_directive
diagnostics
meta
```

단, 많은 필드는 조건부로 생략된다.

### 기본 압축 규칙

- blocked run: preview/action/proof payload 포함
- non-blocked run + `include_previews=false`: preview payload 생략
- non-blocked run + `include_previews=true`: preview payload 포함

이 규칙은 성공 응답이 과하게 무거워지는 문제를 막기 위한 것이다.

---

## 6. Status semantics

`ValidateStatus`:

```rust
Passed
Blocked
Degraded
InternalError
```

`OutcomeStatus`:

```rust
Pass
Fail
Warn
Pending
Skip
```

### `Blocked`

하나 이상의 fail outcome이 있고, dominant blocker가 존재한다.
이때 dominant blocker보다 뒤 rank의 outcome은 `passed_gates`로 승격되지 않고
`diagnostics.pending_invariants` + `next_gate_previews`로만 노출된다.

### `Degraded`

fail은 없지만 다음 중 하나가 있다.

- `OutcomeStatus::Warn`
- `EvidenceMode::Degraded`
- 모든 invariant가 skip

예: JSON/TOML/YAML 파일은 syntax는 strict하게 볼 수 있지만, import/call graph backend가 없으므로 현재는 `degraded`가 될 수 있다.

### `Passed`

fail/warn/degraded가 없는 경우에만 사용한다.

---

## 7. Invariant pipeline / rank order

현재 invariant 등록 순서:

| rank | id | gate | 의미 |
|---:|---|---|---|
| 5 | `target.resolution` | `safety_floor` | target 존재/파일 여부 확인 |
| 10 | `syntax.parseability` | `safety_floor` | JSON/Python/Rust/JS/TS/TOML/YAML strict parse |
| 20 | `refs.resolution` | `safety_floor` | Python/Rust/JS/TS import graph 기반 repo-local import 검사 |
| 60 | `owner.singularity` | `structural_truth` | Python/Rust/JS/TS call graph 기반 owner 단일성 검사 |
| 70 | `arch.layer_boundary` | `structural_truth` | owner map + Python/Rust/JS/TS call graph 기반 layer boundary 검사 |
| 80 | `structure.extractability` | `debt_proof` | Python/Rust/JS/TS top-level structure 기반 seam 검사 |
| 90 | `refactor.proof_closure` | `debt_proof` | proof anchor + Python/Rust/JS/TS structure 기반 refactor 안전성 |

Dominant blocker는 rank가 가장 낮은 fail outcome이다.
Dominant blocker가 생기면 그 뒤 invariant는 내부적으로 계산되더라도
현재 턴 계약에서는 `pending preview` 취급이다.

---

## 8. Invariant details

### 8.1 `target.resolution`

파일이 없거나 directory target이면 여기서 막는다.

- missing file은 syntax 문제가 아니다.
- directory는 현재 지원하지 않는다.
- 둘 다 `target.resolution` blocker가 되어야 한다.

### 8.2 `syntax.parseability`

- JSON: `serde_json` strict parse
- Python: `rustpython-parser` strict parse
- Rust: `syn` strict parse
- TypeScript/JavaScript: `swc` strict parse
- TOML: `toml` strict parse
- YAML: `serde_yaml` strict parse
- unsupported language: conservative/degraded pass

### 8.3 `refs.resolution`

언어별 AST 기반 import graph를 만든다.

- Python: `Stmt::Import` / `Stmt::ImportFrom` + repo-local module index + relative import resolution
- Rust: crate/module tree + `use` / `mod` resolution
- TypeScript/JavaScript: SWC import/`require()` 수집 + nearest `tsconfig.json`의 `baseUrl` / `paths` 해석
- external/unknown import는 무조건 fail하지 않고 warning/degraded 처리

### 8.4 `owner.singularity`

언어별 call graph 기반.

- top-level function/class unit을 본다.
- Rust는 top-level function / impl / inline module unit을 본다.
- TypeScript/JavaScript는 function / class / function-valued variable / namespace unit을 본다.
- unit별 call root를 owner map으로 분류한다.
- 한 unit 안에 여러 owner가 섞이면 fail.
- top-level unit들이 서로 다른 owner로 갈라져도 fail.

예:

```text
json.dumps -> serialization
db.query   -> persistence
```

### 8.5 `arch.layer_boundary`

owner map 기반.

- declared owner: path prefix 기반
- observed owner: call root 기반
- forbidden pair 예:
  - `entry_transport` + `persistence`
  - `binding_viewport` + `persistence`
  - `studio_chat` + `persistence`
  - `entry_transport` + `direct_provider`

### 8.6 `structure.extractability`

현재는 Python/Rust/JS/TS top-level structure 중심.

- top-level defs가 있으면 seam 가능성 상승
- 큰 파일인데 explicit seam이 부족하면 fail

### 8.7 `refactor.proof_closure`

nearby proof anchor를 찾는다.

- snapshot
- test
- golden evidence

없으면 large/high-risk refactor는 막는다.

---

## 9. Owner map

파일:

```text
kait_rust_tools/manifests/validate_owner_map.v0.json
crates/validate-invariants/build.rs
crates/validate-invariants/src/owner_map.rs
```

주요 owner:

```text
entry_transport
binding_viewport
orchestration
execution_unit
session
persistence
direct_provider
tool_runtime
studio_chat
serialization
```

owner map manifest는 build 단계에서 generated Rust constant로 컴파일되고,
runtime은 inline 문자열 분기 대신 그 generated table을 읽는다.

owner map은 두 가지를 제공한다.

1. path prefix -> declared owner
2. call root -> observed owner

확장할 때는 여기에 무작정 문자열을 넣지 말고, KAIT architecture path owner와 맞는지 먼저 확인해야 한다.

---

## 10. Preview contracts

### `plan_preview`

```text
status
headline
suggested_steps
edit_proposals[]
```

### `edit_proposals[]`

```text
id
target_scope
change_kind
summary
rationale
proof_anchor
touched_owners
estimated_blast_radius
```

### `apply_preview`

```text
status
mode
reason
blocked_by[]
diff_candidates[]
apply_plan_artifact
```

### `diff_candidates[]`

```text
id
target_scope
operation
before
after
safety_checks[]
file_patch_intent
```

### `file_patch_intent`

```text
target_file
patch_kind
intent_summary
anchor_strategy
```

### `apply_plan_artifact`

```text
schema_version = validate.apply_plan.v0
target_file
mode
steps[]
```

이 artifact는 아직 실제 patch generator가 소비하지 않는다. 하지만 generator를 붙일 때의 machine-readable input seed다.

---

## 11. CLI behavior

Binary name:

```text
kait-validate
```

Install:

```powershell
cd kait_rust_tools
cargo install --path crates/validate-cli --force
```

Installed path:

```text
%USERPROFILE%\.cargo\bin\kait-validate.exe
```

Usage:

```powershell
kait-validate < input.json
kait-validate --input-file input.json
kait-validate input.json
```

Help:

```powershell
kait-validate --help
```

Windows note:

- UTF-8 BOM in input JSON is stripped.
- KAIT CLIHandler resolves bare command names via effective PATH and `%USERPROFILE%\.cargo\bin` fallback.

---

## 12. KAIT integration

UTCP manual:

```json
{
  "tool_provider": {
    "provider_type": "cli",
    "command_name": "kait-validate",
    "param_style": "json_stdin",
    "output_format": "json"
  }
}
```

Execution owner:

```text
kait_os_main/tools/tool_executor.py
kait_os_main/tools/handlers/cli/cli_handler.py
```

Actual verified call path:

```python
ToolExecutorService().execute_tool_by_name(
    tool_name="validate",
    tool_args={"target": "..."},
    pipeline_state={},
)
```

This path was verified after removing `.cargo/bin` from process PATH. The CLIHandler fallback still resolved `kait-validate`.

---

## 13. Test suite

Primary test file:

```text
crates/validate-cli/tests/golden_snapshots.rs
```

Current suite covers:

- syntax blocker
- refs import graph blocker
- owner call graph blocker
- layer boundary blocker
- extractability blocker
- proof closure blocker
- clean JSON degraded/minimal result
- missing target -> `target.resolution`
- directory target -> `target.resolution`
- CLI `--help`
- CLI `--input-file`
- UTF-8 BOM input
- unknown field rejection

Current expected state:

```powershell
cargo test -p validate-cli
```

Should pass all tests.

Snapshot update when contract intentionally changes:

```powershell
$env:INSTA_UPDATE='always'
cargo test -p validate-cli
```

---

## 14. Common commands

```powershell
cd D:\workspace\kait\kait_rust_tools
cargo check
cargo test -p validate-cli
cargo install --path crates/validate-cli --force
```

Direct smoke:

```powershell
'{"target":"fixtures/clean_sample.json"}' | kait-validate
```

With previews:

```powershell
'{"target":"fixtures/clean_sample.json","include_previews":true}' | kait-validate
```

---

## 15. How to add a new invariant

1. Add module under:

```text
crates/validate-invariants/src/<new_invariant>.rs
```

2. Implement:

```rust
impl Invariant for NewInvariant {
    fn id(&self) -> &'static str { "..." }
    fn gate(&self) -> GateBand { ... }
    fn rank(&self) -> u16 { ... }
    fn evaluate(&self, ctx: &RunContext) -> InvariantOutcome { ... }
}
```

3. Register in:

```text
crates/validate-invariants/src/lib.rs
```

4. Add fixture if behavior is non-trivial.

5. Add or update snapshot test.

6. Run:

```powershell
cargo check
cargo test -p validate-cli
cargo install --path crates/validate-cli --force
```

7. If public contract changed, update:

```text
kait_os_main/utcp/categories/ai_os_runtime/engineering/validate.json
VALIDATE_ENGINE_GUIDE.md
```

---

## 16. How to add a new language backend

Do not pretend unsupported languages are strict.

Recommended pattern:

1. Add language-specific analysis module.
2. Use strict parser if available.
3. Add `EvidenceMode::Strict` only when actual strict evidence exists.
4. Otherwise return degraded result or skip.
5. Update status expectations accordingly.

Current strict backends already shipped:

- Rust: `syn`
- TypeScript/JavaScript: `swc`
- TOML/YAML: strict parser for config validation

Potential next backends:

- Go
- Java
- C#
- Kotlin

---

## 17. Known limitations

### Structural backend scope

The strongest structural backends are currently:

- Python
- Rust
- TypeScript/JavaScript

Config/data languages (`JSON`, `TOML`, `YAML`) still have strict syntax but no real import/call graph backend, so owner/layer analysis remains degraded there.

### Directory target unsupported

Directory-wide validation is intentionally blocked for now. Do not re-enable directory pass until actual traversal semantics exist.

### No real patch generator yet

`apply_preview` and `apply_plan_artifact` are machine-readable preview artifacts, not actual file mutation.

A real dry-run patch generator still needs:

- anchor resolver
- patch synthesis owner
- diff rendering
- proof rerun loop
- no-regression guard

### Budget/mode knobs removed

Do not re-add `mode/profile/analysis_budget_ms` until the engine actually enforces them.

---

## 18. Caliber feedback already addressed

Caliber identified these issues:

- misleading knobs
- dead degraded/internal status
- directory false-positive pass
- missing target misclassified as syntax
- pass payload too heavy
- implementation-centric description

Current state addresses them by:

- removing unsupported knobs from public input
- adding `target.resolution`
- blocking directories
- using `Degraded` honestly
- making preview payload opt-in for non-blocked runs
- updating manual/help text with current limitations

---

## 19. Next recommended work

1. Add real Rust/TS structural backends.
2. Add directory-wide validation semantics instead of blocking directories.
3. Build actual dry-run patch generator consuming `validate.apply_plan.v0`.
4. Add performance cache for import graph/module index.
5. Keep the owner-map manifest authoritative and grow codegen/runtime caches around it instead of re-inlining rules.

---

## 20. Final mental model

`validate` is not a linter.
It is a staged verification engine that tells the AI:

```text
What is the first real blocker?
What lower-priority blockers are already visible?
What kind of edit should be planned?
What proof must close before applying anything?
```

If an extension does not strengthen one of those questions, it probably does not belong in validate.
