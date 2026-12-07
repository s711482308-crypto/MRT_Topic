# 重跑 GitMCP 公開查詢

在這份手冊的 `gitmcp` 目錄開啟終端，以 Python 3.9 以上執行[隨附的腳本](../scripts/verify_gitmcp.py)。範例使用 Requests 的固定版本，分別讀取 README 和 `src/requests/api.py`。執行時需要 HTTPS 網路。

```text
python scripts/verify_gitmcp.py --repository psf/requests --query "def request" --doc-marker HTTP --doc-marker requests.get --ref 3c7baaa05ab4aa49cc819ce3a819d260de19c157 --doc-path README.md --code-path src/requests/api.py --code-marker "def request(" --code-marker "def get("
```

| 輸出欄位 | 怎麼判讀 |
| --- | --- |
| `documentation`、`source_read` | 分別列出來源、文字長度、缺少的標記與內容摘錄。兩項 `verified` 都為真時退出碼為 0。 |
| `code_search` | 表示搜尋是否找到對應儲存庫的檔案。搜尋未確認但兩項本文讀取成功時，`status` 會單獨標明。 |
| `requests` | 逐筆列出這次送出的 endpoint、JSON 與標頭名稱。可核對其中使用的儲存庫、搜尋字串與公開 URL。 |
| `server`、`tool_names` | 顯示執行當下協商的版本與服務提供的工具。 |

改查其他公開專案時，配套更換儲存庫、版本、文件與程式碼路徑，以及預期出現在各檔中的標記。輸出中的內容雜湊可用於比較兩次收到的文字；Git blob 雜湊另外包含物件類型與長度。
