# CLI Offload

Project-owned external CLI offloading skills kept outside the `mattpocock/skills` synchronization boundary.

- [`cli-worker`](cli-worker/SKILL.md) — Offload large implementations (`>= 4` files or `>= 300` LOC), fresh-context subagent reviews, and high-token codebase sweeps to local Claude CLI or Codex CLI while Gemini owns planning, architectural contracts, and final verification.
- [`cross-review`](cross-review/SKILL.md) — Run parallel adversarial cross-model review with Claude CLI and Codex CLI on a diff, branch, or critical module, then verify and deduplicate findings on Gemini.

---

## 快速上手（3 步驟開始用）

這套機制會把**大型實作**與**大專案掃描**交給本機的 Claude CLI／Codex CLI 處理，由 Gemini 負責規劃與最終驗收，並將個人模型設定儲存在家目錄的 **`~/.config/cli-offload/config.json`**（與 `~/.agents` 隔離，更新套件時不會被覆蓋）。

### 第 1 步：首次使用（只問這一次）

啟用 `cli-offload` 後首次需要外包時，Agent 會先執行零額度 `--check` 偵測本機可用模型，並在對話中彈出一次選擇卡片讓你挑方案；選定後自動存檔，之後開啟任何新對話或專案都不再重複打擾。

> 若當下處於唯讀的 Plan Mode，會先將你選的模型直接套用於該次唯讀任務，等進入可寫回合後再寫入設定檔。

### 第 2 步：挑選方案

| 方案 | 適合對象 | 平常用哪個模型（`fast` / `balanced`） | 高階審查（`deep` / `/cross-review`） |
| :--- | :--- | :--- | :--- |
| **`eco`（推薦，內建預設）** | Pro／Plus 或額度有限的訂閱 | `claude-sonnet-5.5` / `gpt-6.2-sol` | `claude-opus-5.5` / `gpt-6.2-astra`（執行前先詢問） |
| **`cli-default`** | 習慣在各 CLI 自己切模型的人 | 省略旗標，完全沿用 `~/.claude/settings.json` 與 `~/.codex/config.toml` | 同左（執行前先詢問） |
| **`burn`** | Max／Team 等重度訂閱 | `balanced` 用 `claude-opus-5.5` / `gpt-6.2-astra` | `claude-fable-5.2` / `gpt-6.2-astra`（免問直接執行） |
| **逐檔自訂** | 需要混搭特定型號者 | 透過 `--set-profile` 個別指派 `fast` / `balanced` | 透過 `--set-profile` 個別指派 `deep` |

### 第 3 步：平常怎麼操作（用說的就行）

- **日常開發**：設定完成後完全自動，照平常一樣請 Agent 掃描大專案或實作多檔功能即可。
- **高消費提醒**：在 `eco` 與 `cli-default` 模式下，只要觸及 `deep` 或 `/cross-review`，Agent 會先停下來問一次：**① 直接執行 `deep`、② 降回 `balanced` 省額度、還是 ③ 只跑單一後端**（若你當回合已明確指定跑 `deep` 則直接執行）。
- **臨時只換這一次**：直接在對話告訴 Agent（例如「這題比較難，這次改用 `opus`」或「這次改跑 Codex `sol`」），僅套用當次，不改動設定檔。
- **之後想永久改方案**：直接對 Agent 說「幫我重設 cli-offload 模型設定」，即可重新挑選並覆寫。

---

## 常用指令與進階設定

以下指令皆**不消耗外部 CLI 額度**：

```bash
# 檢查本機 CLI 登入狀態、有效設定與實機解析模型
python skills/cli-offload/cli-worker/scripts/cli_worker.py --check

# 檢視目前生效的設定檔與各檔位對應模型
python skills/cli-offload/cli-worker/scripts/cli_worker.py --show-config

# 切換預設組（eco / cli-default / burn）
python skills/cli-offload/cli-worker/scripts/cli_worker.py --set-config --preset eco

# 鎖定最高檔位上限（例如就算呼叫 deep 也強制壓在 balanced，尾標會註記 capped_from=deep）
python skills/cli-offload/cli-worker/scripts/cli_worker.py --set-config --max-profile balanced

# 刪除個人設定檔，回到未設定狀態（套用內建 eco 預設）
python skills/cli-offload/cli-worker/scripts/cli_worker.py --reset-config
```

<details>
<summary>進階設定：逐檔自訂模型、環境變數、優先順序、設定檔範例與維護指令</summary>

#### 1. 逐檔自訂模型

```bash
# 格式：<tier>:<backend>:<model>[:<effort>]（可重複指定；切換 preset 預設會清除舊覆寫，可加 --keep-profile-overrides 保留）
python skills/cli-offload/cli-worker/scripts/cli_worker.py --set-config --set-profile deep:claude:opus:high --set-profile balanced:codex:sol:medium

# 清除逐檔覆寫
python skills/cli-offload/cli-worker/scripts/cli_worker.py --set-config --clear-profile-overrides
```

#### 2. 環境變數覆寫（適合單一終端機視窗或專案環境）

- `CLI_OFFLOAD_CONFIG_FILE`：指定替代的設定檔路徑。
- `CLI_OFFLOAD_BACKEND`：覆寫預設後端（`auto` / `claude` / `codex`）。
- `CLI_OFFLOAD_PROFILE`：覆寫預設檔位（`fast` / `balanced` / `deep` / `cli-default`）。
- `CLI_OFFLOAD_MAX_PROFILE`：硬性封頂最高檔位（`fast` / `balanced` / `deep`）。

#### 3. 四層解析優先順序（由高到低）

1. **單次 CLI 旗標**：`--backend` / `--profile` / `--model` / `--effort`（傳 `default` 則省略該旗標）。
2. **環境變數**：`CLI_OFFLOAD_BACKEND` / `CLI_OFFLOAD_PROFILE` / `CLI_OFFLOAD_MAX_PROFILE`。
3. **個人設定檔**：`~/.config/cli-offload/config.json`（先看 `profiles.<tier>.<backend>`，再看 `respectCliDefault` 與 `preset`）。
4. **內建安全預設**：`eco`（`fast`／`balanced` = `sonnet`／`sol`，`deep` = `opus`／`astra`，`confirmBeforeDeep = true`）。

#### 4. `~/.config/cli-offload/config.json` 設定檔範例

```json
{
  "version": 1,
  "preset": "eco",
  "defaultBackend": "auto",
  "respectCliDefault": false,
  "maxProfile": "deep",
  "confirmBeforeDeep": true,
  "profiles": {
    "deep": {
      "claude": { "model": "opus", "effort": "high" }
    }
  }
}
```

#### 5. 維護與工作樹管理指令

```bash
python skills/cli-offload/cli-worker/scripts/cli_worker.py --scan-size --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --stats --days 30
python skills/cli-offload/cli-worker/scripts/cli_worker.py --list-worktrees --cwd "<repo-root>"
python skills/cli-offload/cli-worker/scripts/cli_worker.py --cleanup-worktree <target> --cwd "<repo-root>"
```

</details>

---

## 派工規則與模型對照（參考）

這套機制採 **「兩階段派工」**：第一階（`L0–L4`，讀寫門檻各自獨立）決定是否外包、隔離權限（`--mode`）與併發上限；第二階依設定組與難度挑選模型檔（`--profile`）。

### 任務分級（`L0–L4`）

| 分級 | 觸發條件 | 執行者與隔離模式 | 搭配檔位與說明 |
| :--- | :--- | :--- | :--- |
| **L0 原生專屬** | 瀏覽器互動、生圖、Google Workspace、`kicad-cli`、明確 `/swarm` | Antigravity 原生路徑（單一 KiCad PCB 禁平行寫入） | 不進入外部 CLI |
| **L1 本機直做** | 規劃、契約、中小型專案（`< 100` 檔且 `< 500 KB`）閱讀、小改動（`1–3` 檔且 `< 300` 行）、預設審查／研究、驗收 | **Gemini 本體**（`0×` 外部額度） | `code-review`／`design-review`／`doc-drift`／`research` 預設走原生工具與子代理 |
| **L2 大專案探索** | 有效檔案 `>= 100` 檔 **或** `>= 500 KB` | 單一 `cli-worker`，`--mode readonly`（Claude 停用 `Agent`/`Task` 防止遞迴燒額度） | 粗掃用 `fast`（`gpt-6.2-sol` 具 500K 視窗）；深追切 `balanced` 搭 `--persist-session` + `--resume` |
| **L3 獨立／跨模型審查** | `/cross-review`，或經使用者指定／允許的外包審查與高風險複審（免 Git commit） | 最多 **1 Claude + 1 Codex** 平行；盲審 `--mode cold`、實碼 `--mode readonly` | 例行／複審用 `balanced`；`/cross-review` 升至 `deep`（受 `confirmBeforeDeep` 與 `maxProfile` 節制） |
| **L4 大型實作與多檔寫入** | 預估寫入 `>= 4` 檔 **或** `>= 300` 行（不受專案總檔案數限制） | 單一 `cli-worker`，預設 `--mode worktree`；無 `HEAD`／非 Git／需讀未 commit 骨架時自動退回嚴格序列 `--mode edit` | 樣板／單元測試用 `fast`，核心開發用 `balanced`；預設 `--timeout 900`、`--max-turns 45–60`；易產生大腳本（`>= ~500` 行）或大型檔案（`>= 200 KB`）的任務須加 `--persist-session`、分段執行，重型單階段可調高至 `--timeout 1200` |

### 預設組與統一版本號對照表

所有日誌、`--check`、`[cli-worker]` 尾標與 `history.jsonl` 一律顯示 **小寫＋小數點統一版本號**，由 `cli_worker.py` 依本機目錄（`~/.claude/cache/model-catalog` + `~/.claude.json` 與 `$CODEX_HOME/models_cache.json`）動態解析最新實機版本：

| 檔位／定位 | `eco`（內建預設） | `burn`（Max／Team） | `cli-default` | 推理強度 | 補充說明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`fast`** | `claude-sonnet-5.5` / `gpt-6.2-sol` | `claude-sonnet-5.5` / `gpt-6.2-sol` | 沿用 CLI 預設 | `medium` | 粗掃與大量樣板／單元測試；`gpt-6.2-sol` 具 500K context window |
| **`balanced`（預設）** | `claude-sonnet-5.5` / `gpt-6.2-sol` | `claude-opus-5.5` / `gpt-6.2-astra` | 沿用 CLI 預設 | `medium` | `eco` 穩守高性價比主力；`burn` 升雙旗艦 |
| **`deep`** | `claude-opus-5.5` / `gpt-6.2-astra` | `claude-fable-5.2` / `gpt-6.2-astra` | 沿用 CLI 預設 | `high` | `claude-fable-5.2` 實測常達 320–350s，建議 `--timeout 480`–`600`（`NotificationTimeoutSeconds >= 630`）；若帳戶目錄無 Fable 則自動降回最新 Opus |
| **手動輕量／極限**（非預設） | `claude-haiku-5.5`／`gpt-6.1-terra`／`gpt-6-luna`／`claude-fable-5.2` | 同左 | 同左 | 依手動 `--effort` | `--model` 可單次指定輕量或特化型號（`cli_worker.py` 目前未封裝 `--image` 附圖參數）；`xhigh`／`max`／`ultra`（`ultra` 僅限 Codex）消耗約 `>= 3.5×` 且須調高 `--timeout 600` |

### 四條防呆原則

1. **頭尾閉環在 L1**：先以 `--scan-size` 確認讀寫門檻與 `worktreeReady`；外包回傳的路徑與行號一律視為不可信資料，須由 Gemini 抽讀 `±20` 行核實、審 diff 並執行定向測試。
2. **Plan-Exit 分流與選用複審**：Planner 達 L4 門檻改寫精簡架構契約並於計畫直接排定 `cli-worker`；高風險邏輯（解析器、幾何／數學轉換、安全／驗證、並行、狀態機）驗收後先詢問使用者再決定是否補跑對向供應商複審。
3. **權限跟任務層走、檔位跟個人設定走**：盲審鎖 `cold`、唯讀鎖 `readonly`（Claude 停用 `Agent`/`Task`）、寫入優先 `worktree`；實際模型依四層優先序與 `maxProfile` 封頂解析。
4. **併發鎖與失敗不靜默降轉**：透過 `claude.lock` / `codex.lock` 強制單一供應商 `concurrency = 1`（跨模型最多平行 2 支）；未登入、報錯或額度耗盡時直接回報原因，不自動重試或偷換供應商。
