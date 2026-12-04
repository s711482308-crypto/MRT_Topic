# MRT 開發手冊

MRT 是在本機執行的影片與攝影機分析服務，包含可擴充的資料流節點，以及用來管理來源、編輯流程和監看結果的 TypeScript 工作台。後端負責來源、工作、模型與分析結果；前端負責操作、編輯草稿、狀態呈現及媒體播放。

這份手冊提供人類閱讀的完整開發文件。可先依下方情境找到入口，再閱讀本目錄 `references/` 中的領域指引、規格及驗證流程。

## 啟動與停止

需要 Python 3.10+ 與 Node.js 22.12+。在專案根目錄執行：

```powershell
.\start.ps1
```

預設工作台位址為 [http://127.0.0.1:8765](http://127.0.0.1:8765)。初次準備開發環境可加上 `-Dev` 安裝並檢查開發工具；連接埠可用 `-Port` 指定。

正常停止時，在原服務終端按 Ctrl+C；需要從另一個終端停止時執行：

```powershell
.\stop.ps1
```

環境位置、啟停參數、工作台操作與開發檢查命令，見 [操作與驗證](references/operations.md)。該頁也說明新增來源、編輯流程、套用設定、開始分析及停止批次的操作。

## 先理解系統

實際執行入口與設定位置如下，可先從入口追蹤本次要修改的行為：

| 入口 | 執行與資料來源 |
| --- | --- |
| [backend/server.py](../../../backend/server.py) | 以 `app.application:build_app` factory 組合 FastAPI 服務；實作在 [application.py](../../../backend/src/app/application.py) |
| [frontend/src/main.ts](../../../frontend/src/main.ts) | 載入樣式並呼叫工作台組合器；使用原生 TypeScript 與 Vite |
| [assets/backend/pipeline.json](../../../assets/backend/pipeline.json) | 目前流程設定；讀取與驗證由 [Settings](../../../backend/src/server/core/config.py) 管理，實際預設與限制仍以宣告為準 |

第一次接手專案時，建議沿這條路線閱讀：

1. [架構與交互邊界](references/architecture.md)：先掌握應用組合、API、服務、圖執行、節點套件及前端功能各自擁有的責任，再找到要修改的模組。
2. [工作、播放與資料生命週期](references/runtime-lifecycle.md)：理解批次、單來源與群組狀態，從擷取、分析到播放的交互，以及停止、取消和資源釋放的差異。
3. [節點 SDK 與套件擴充](references/node-sdk.md)：需要擴充分析流程時，再閱讀套件探索、具名接點、設定 Schema、typed 模型資源和逐幀邏輯的契約。
4. [節點資源與語言表](references/node-assets.md)：需要權重、部署檔、上傳欄位或節點文案時，核對資源邊界與表單宣告方式。

實際流程由專案設定決定。參數、欄位型別、預設值與驗證限制，以程式宣告及模型部署契約為準；閱讀文件時可沿各頁的原始碼連結核對。

## 按工作情境閱讀

| 要完成的工作 | 建議閱讀順序與重點 |
| --- | --- |
| 開發後端功能或調整服務協調 | [架構邊界](references/architecture.md) → [後端修改指引](references/backend.md) → [生命週期](references/runtime-lifecycle.md)。先確認交易入口、狀態擁有權與失敗清理，再修改實作。 |
| 新增來源、修改鏡頭連接或探測失敗 | [後端來源指引](references/backend.md#來源接入與鏡頭探測) → [操作指引](references/operations.md#開發檢查)。追來源描述、隔離首幀探測與 catalog 保存；先用探測替身回歸，涉及實體鏡頭時另列整合驗證。 |
| 修改工作台、畫布、表單或 UI | [前端修改指引](references/frontend.md) → [架構邊界](references/architecture.md)。留意編輯草稿、復原／重做、請求取消、焦點與狀態權威；涉及媒體再讀播放指引。 |
| 修改 API、CLI、設定格式或公開呼叫方式 | [腳本與介面指引](references/interfaces.md) → 對應的領域指引。沿宣告端與呼叫端檢查名稱、預設、限制、錯誤及相容格式。 |
| 新增自訂節點 | [節點 SDK](references/node-sdk.md) → [資源與語言表](references/node-assets.md) → [擴充驗證流程](references/node-extension-validation.md)。從宣告、設定與接線一路驗收到執行，完成後還原測試資源。 |
| 替換模型或調整逐幀、時序與追蹤行為 | [推論修改指引](references/inference.md) → [節點 SDK](references/node-sdk.md) → [生命週期](references/runtime-lifecycle.md)。核對部署契約、採樣尺度、模型擁有權及觀測時鐘。 |
| 排查播放緩衝、FPS、疊框對齊或尾幀 | [播放修改指引](references/playback.md) → [生命週期](references/runtime-lifecycle.md)。依來源時間、呈現時鐘、精確 metadata 和租用釋放的位置定位問題。 |
| 修改 RTC 依賴或處理 STUN／關閉競態 | [RTC 相容與交易回歸](references/rtc-compatibility.md) → [播放修改指引](references/playback.md)。先分清版本回補與事件迴圈問題，再執行對應回歸。 |
| 驗證多來源、影片／鏡頭混合與批次停止 | [批次驗證流程](references/batch-validation.md) → [生命週期](references/runtime-lifecycle.md) → [操作指引](references/operations.md)。依案例檢查控制重連、切換來源、時鐘隔離及測後清理。 |

## 選擇驗證範圍

先從 [操作指引的開發檢查](references/operations.md#開發檢查) 取得相關單檔測試與改動檔 lint 命令；跨域或難以隔離影響時再擴大後端回歸，不為每次小修改跑全部檢查。後端服務及圖執行看 [後端指引](references/backend.md)，編輯狀態與介面看 [前端指引](references/frontend.md)，公開輸入輸出看 [介面指引](references/interfaces.md)。前端使用實際存在的 build 腳本完成型別與建置檢查。

產物已存在不代表與目前原始碼一致。驗證前依修改的原始碼、manifest 或分支差異更新相關產物，記錄實際命令及結果；生成檔與執行資料的不同保留規則見 [操作指引](references/operations.md#生成產物與執行資料)。

擴充節點時使用 [自訂節點擴充驗證](references/node-extension-validation.md)；涉及多來源與鏡頭時使用 [批次驗證](references/batch-validation.md)。播放排程、逐幀對齊和 RTC 相容性各有 [播放回歸入口](references/playback.md) 與 [交易回歸方法](references/rtc-compatibility.md#交易回歸與升級)。

執行整合驗證前，先確認 [資料保存與清理條件](references/runtime-lifecycle.md#資料保存與清理)。測後依案例清理本次建立的來源、連線與資源，保留尚未用完的鏡頭原始輸入，並核對原設定及既有資料。

## 完整文件索引

| 文件 | 內容 |
| --- | --- |
| [操作與驗證](references/operations.md) | 環境、啟停、工作台操作與開發命令 |
| [架構與交互邊界](references/architecture.md) | 模組責任、依賴方向、來源探測與設定交易 |
| [工作、播放與資料生命週期](references/runtime-lifecycle.md) | 批次與相容入口、狀態、傳輸、時鐘及資料保留 |
| [後端修改指引](references/backend.md) | 服務協調、圖執行驗證與失敗清理 |
| [前端修改指引](references/frontend.md) | 功能分層、編輯狀態、通訊及共用 UI |
| [腳本與介面指引](references/interfaces.md) | CLI、傳輸、設定與 SDK 的契約變更方法 |
| [推論修改指引](references/inference.md) | 模型契約、逐幀與時序推論、追蹤及跨來源關聯 |
| [播放修改指引](references/playback.md) | 分段播放、緩衝、逐幀對齊及媒體清理 |
| [節點 SDK 與套件擴充](references/node-sdk.md) | 套件探索、薄節點、typed 接點、設定與模型介面 |
| [節點資源與語言表](references/node-assets.md) | 包內資源、上傳、Schema 欄位與節點文案 |
| [自訂節點擴充驗證](references/node-extension-validation.md) | 臨時節點的載入、設定、接線、執行驗收與還原 |
| [多來源與混合批次驗證](references/batch-validation.md) | 批次分析、停止、控制恢復、資源驗收及測後清理 |
| [RTC 相容與 STUN 交易回歸](references/rtc-compatibility.md) | Python／aioice 相容範圍、回補邊界及升級驗證 |

## 私人通用技能來源

跨專案的通用開發技能由 GitHub 帳戶 `s711482308-crypto` 的私人儲存庫 `s711482308-crypto/project-skills` 提供。本專案的[來源設定](../../../.codex/remote-skills.json)與[讀取程式](../../../.codex/scripts/read-remote-skills.py)都在專案內；程式使用電腦上既有的 GitHub 憑證，不在設定檔保存密鑰。

在專案根目錄檢查身分、私人狀態與可讀性：

```powershell
python .codex/scripts/read-remote-skills.py
```

閱讀個別通用技能：

```powershell
python .codex/scripts/read-remote-skills.py --path skills/project-development/SKILL.md
```

身分、儲存庫或私人狀態不符時，程式停止讀取。一般查詢只在記憶體中處理來源；GitMCP 用於外部公開專案文件，不是此私人來源的驗證入口。雲端寫入需要使用者明確指定同步該儲存庫；驗證暫存放在本專案內並於完成後清除，MRT 本身不推送。

## 文件維護

這是獨立、人工維護的人類完整版；Codex 另有獨立的精簡摘要。功能、公開契約、操作或驗證方式變更時，由修改者同步維護本手冊與 Codex 摘要。兩份文件的同步維護由人工作業完成。

技能入口、條件路由與驗證範圍的設計依據，見 [大型專案參考與本地取捨](references/skill-design.md)。

本手冊的詳細領域指引與規格都保存在自己的 `references/`。同一份人類文件中的規格或流程由對應頁面維護，其他頁面以連結導讀，讓讀者沿情境找到完整說明。
