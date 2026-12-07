# GitMCP 公開專案查詢手冊

GitMCP 是遠端 MCP 文件與程式碼查詢服務，適合理解第三方公開 GitHub 專案、查找擴充入口與核對實作證據。它不提供 Git 提交、推送或私人 repository 授權管理。

## 選擇連線方式

依 [官方接入說明](https://github.com/idosal/git-mcp#-getting-started)，可使用下列 endpoint：

| 目標 | 遠端 URL |
| --- | --- |
| 查詢時選擇不同專案 | `https://gitmcp.io/docs` |
| 固定公開 repository | `https://gitmcp.io/{owner}/{repo}` |
| GitHub Pages | `https://{owner}.gitmcp.io/{repo}` |

用戶端向上述 URL 發出連線，本機專案無須對外開放連入服務。

Codex 專案層級設定的最小範例是：

```toml
[mcp_servers.gitmcp]
url = "https://gitmcp.io/docs"
```

設定放在目標專案 `.codex/config.toml` 時，需依 client 的專案信任機制啟用並重新載入連線。其他 MCP client 使用自己的設定格式；TOML 不能直接當成 JSON 設定使用。細節可查 [Codex 官方 MCP 文件](https://developers.openai.com/codex/mcp/)。

GitMCP 的託管服務查詢公開內容。私人來源採用該來源已授權的存取方式，憑證留在原有工具內。[官方服務定位](https://github.com/idosal/git-mcp#-privacy)

## 先確認查詢身分與工具

核對使用者指定的 repository URL 與 `owner/repo`。已知目標時直接使用，避免被同名套件或非官方 fork 取代。

連線後先讀實際工具清單與 schema。工具名稱會受到 client 命名空間及固定 repository 模式影響，參數以已連線清單為準。[官方通用工具實作](https://github.com/idosal/git-mcp/blob/main/src/api/tools/repoHandlers/GenericRepoHandler.ts)提供目前設計的參考。

| 通用模式工具 | 用途 |
| --- | --- |
| `match_common_libs_owner_repo_mapping` | 只有函式庫名稱時協助找 repository |
| `fetch_generic_documentation` | 取得主要文件或文件索引 |
| `search_generic_documentation` | 查特定主題的相關文件 |
| `search_generic_code` | 找程式碼與具體檔案結果 |
| `fetch_generic_url_content` | 讀取引用的公開絕對 URL |

## 從問題取得足夠證據

先問一個具體問題，例如「這個公開專案如何加入新的輸出格式」。依問題查使用文件與範例，定位公開介面；需要全貌時才取主要文件，再用程式碼搜尋核對宣告、呼叫端及測試。

搜尋結果只列出檔案時，仍需讀到對應內容才能支持實作結論。文件索引也應與實際使用文件分開，避免把「找到入口」當成「已核對行為」。

結論附上可追溯來源，分清文件承諾、程式碼觀察及尚未在本地執行的部分。工具回傳 HTTP 200，或文字提到 repository 名稱，都不足以證明資料讀取成功。

## 查詢不到預期內容時

- 工具清單為空時，核對用戶端設定與連線，或直接查官方公開頁面並註明來源。
- 出現 `No documentation found` 時，確認公開性、`owner/repo` 及文件位置。
- 通用工具若未提供 branch、tag 或 commit 參數，需以含固定 commit 的公開原始碼 URL 讀取指定版本，再核對所需符號。

## 重跑連線與內容驗證

要檢查實際送出的查詢，以及文件、搜尋與指定版本原始碼各自能否讀取，依[可重跑的驗證步驟](references/live-verification.md)執行。
