# 驗證 GitMCP 的回傳內容

以 Python 3.9 以上在技能目錄執行[驗證腳本](../scripts/verify_gitmcp.py)。需要能連線到 GitMCP，參數使用公開儲存庫內的檔案與識別字。

```text
python scripts/verify_gitmcp.py --repository psf/requests --query "def request" --doc-marker HTTP --doc-marker requests.get --ref 3c7baaa05ab4aa49cc819ce3a819d260de19c157 --doc-path README.md --code-path src/requests/api.py --code-marker "def request(" --code-marker "def get("
```

回傳 JSON 的 `documentation.verified` 與 `source_read.verified` 代表指定文件與程式碼皆取得內容並找到對應標記。兩者通過時退出碼為 0。`code_search.verified` 單獨反映搜尋是否取得該儲存庫的具體檔案結果。

查出站資料時讀取同一份輸出的 `requests`，其中列出每次送出的 URL、JSON 與標頭名稱。版本及工具清單以本次回傳為準。
