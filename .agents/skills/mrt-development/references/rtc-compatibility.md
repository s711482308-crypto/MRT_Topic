# RTC 相容與 STUN 交易回歸

改 Python／aioice／RTC 或交易 guard 時讀取；Windows loop 另依 [啟動環境](operations.md#啟動環境)。

## Python 與依賴選擇

[pyproject](../../../../pyproject.toml) 維護 Python 支援，[requirements](../../../../backend/requirements.txt) 維護 markers：Python 3.10 固定 aioice 0.10.2 並回補；3.11+ 用官方 0.11+ 修正版。不能直接提高最低 aioice 而破壞 3.10；Windows UDP 關閉與 STUN retry 競態是兩個問題。

## 修正與責任邊界

- Future 已完成但 run.finally 尚未取消同輪到期 retry，可能多送封包／再次完成 Future；不是只處理重複 response。
- [aioice_compat.py](../../../../backend/src/server/media/aioice_compat.py) 僅在實際 aioice 精確 0.10.2 加 done guard；未完成委派原 retry，保留預算／退避／逾時。其他版本不碰私有方法，不另依 Python 分支。
- PeerManager 建構時、任何 peer／排程前安裝；匯入不安裝，重複初始化不重包，已排程 bound callback 不會因熱補丁更新。
- 不改 .venv、不複製交易算法、不吞 callback／日誌錯誤；部分 peer 建立失敗仍釋放 lease，done guard 不允許提早關 decoder。

## 交易回歸與升級

用正式 StunProtocol.request／TimerHandle 可控地重現同輪先完成或取消 Future、後到期 retry，不靠 sleep／負載。驗成功、錯誤及取消無多餘發送；正常交易仍重送、最後 TransactionTimeout，遲到回覆不改終態。核對交易表／timer 清理、observer 解引用後可回收、排除版本不觸私有介面；負向對照只在獨立測試程序記憶體還原未修方法。

回歸：[STUN](../../../../backend/tests/test_stun_transactions.py)、[Peer](../../../../backend/tests/test_media_peers.py)，再依影響選 [批次整合](batch-validation.md)。移除回補前，所有支援 Python 都須可裝官方修正版，同步更新 Python 宣告／requirements，再移除模組／掛接；保留仍有效的交易及資源回歸。
