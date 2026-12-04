# 前端修改

- `frontend/src/app` 組合功能與共用控制連線；`features/{workflow,sources,monitoring}` 擁有各自狀態／型別；shared 不依賴 feature，後端是設定與分析結果權威。
- 草稿、畫布、表單與復原／重做使用同份資料。上傳成功且原節點仍有效才改草稿；換節點、暫停或關閉時取消舊請求／忽略遲到回覆。
- catalog／Schema 產生接點與表單，不新增 kind 分支；設定 revision 改變只在編輯器可見且無未存草稿時載入，隱藏時延後。
- 快捷鍵限畫布取得焦點，保留輸入、IME、其他面板及說明窗操作。
- 共用樣式／主題／UI 語系在 `assets/frontend`，節點文案在包內；沿用語意 token、容器樣式、i18n 無障礙名稱及各操作狀態，未知級別中性呈現。
- 改同步／重連讀 [控制契約](runtime-lifecycle.md#控制狀態與同步)；改監看視訊、overlay、緩衝／釋放才讀 [播放](playback.md)。

執行 `npm --prefix frontend run build`；交互修改另驗相關焦點、遲到請求與切換情境。
