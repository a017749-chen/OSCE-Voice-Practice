# 教師與維護說明

本專案提供**病史詢問**、**醫病溝通與衛教**及**病情解釋及臨床處置**三種虛構示範，以及從 idea 生成教案、扮演病人、結束後回饋的指令。每題有考生指引、完整教案、語音包及 `case.json`；語音包可直接交給 ChatGPT（網頁版或 App）。

## 教師使用前

1. 對照學員程度與教學目標，審閱臨床情境、陽性與陰性線索、病人可能的回答和情緒變化，並確認常規基線背景（既往史、用藥、過敏、生活與工作脈絡、既有理解）皆已寫入 `facts`。
2. 依各項 0／1／2 錨點練習評分；確認觸及評分項目的 SP 提問條件與分數上限（病情解釋站尤須確認 SP 不在開場主動追問治療選項與風險以免餵分）。
3. 讓學生以外部 8 分鐘計時試跑，核對開頭「載入確認」筆數、語音辨識、封閉世界未知回應（未設定項目不亂答正常／陰性）及回饋與逐字稿是否相符；可參考回饋第 5 項「教案範圍外提問與防編造稽核」將高頻超綱問題補入下一版 `facts`。
4. 缺乏完整逐字稿時，將無法判斷的項目列 NA，僅報可評項目小計。不得將缺段直接視為未做到。

三題現階段尚未完成人類語音測試、教師臨床審閱或評分校準；不宣稱正式考試效度。

## 病例來源與同步

每題的 `examples/<站次>/case.json` 是此公開版的病例資料來源；`candidate.md`、`lesson.md`、`voice-packet.txt` 與 `lesson.yaml` 是匯出結果。修改病例時，應重新匯出並檢查不同檔案的一致性；不要手動只改其中一份後當作同步完成。Word 需另行產生或編修並逐頁檢視。

三份附帶 Word 使用既有教案格式作底稿；公開副本清理了原範本文件屬性，並把考官任務提示改為形成性練習用語。原格式與參考教案不等同最新國考規範。

臨床內容背景：

- HX-001：[NIDDK 膽結石症狀與原因](https://www.niddk.nih.gov/health-information/digestive-diseases/gallstones/symptoms-causes)，查閱於 2026-10-26。示範病人並未確診。
- COM-001：[NIDDK 糖尿病前期](https://www.niddk.nih.gov/health-information/diabetes/overview/what-is-diabetes/prediabetes-insulin-resistance)，查閱於 2026-10-26。個案三個月回診為虛構情境設定，並非通用追蹤間隔。
- EXP-001：[NIDDK 闌尾炎](https://www.niddk.nih.gov/health-information/digestive-diseases/appendicitis)，查閱於 2026-11-01。示範情境之檢驗影像數值與工作帶班脈絡為虛構設計。

## 代理與匯出器如何分工

在 Codex 開啟解壓後的套件根目錄，輸入「$osce-practice-coordinator 急診胸痛，練問病史，12 項」。代理可自行規劃配分、撰寫虛構病例並呼叫匯出器。模型負責出題，Python 工具負責計數、交叉檢查和產檔。學生用 ChatGPT 網頁版時只需 prompts/idea-to-case.txt。

網頁出題後若要轉入本機工具，請在出題學習模式附上 [病例 Schema](../.agents/skills/osce-practice-coordinator/references/case.schema.json) 和[欄位說明](../.agents/skills/osce-practice-coordinator/references/case-format.md)，請模型依 1.1 版輸出同一病例的完整 case.json。下載後用下方的 --check 檢查，修正錯誤再匯出。直接使用語音練習可略過這一步。

## 教師重現匯出

在套件根目錄中執行下列指令。第一行安裝文字匯出依賴，後三行可各自單獨使用。

~~~text
python -m pip install -r requirements.txt
python .agents/skills/osce-practice-coordinator/scripts/package_case.py --plan history --items 12
python .agents/skills/osce-practice-coordinator/scripts/package_case.py examples/HX-001/case.json --check
python .agents/skills/osce-practice-coordinator/scripts/package_case.py examples/HX-001/case.json --out output/HX-001
~~~

--plan 計算配分建議，支援 history、communication、explanation。--check 只檢查病例，不寫檔。--out 產出考生指引、教師教案、語音 TXT、教案 YAML 和檔案雜湊清單。請選新資料夾，已有內容會停止。--rules 可另指定相容的規則檔。

### 一次產出 Word 和結構報告

使用可信的本機 OSCE-development 目錄，需備妥對應站型的範本、rules.yaml、scripts 及該引擎的 Python 套件（含 python-docx）。將下列 ENGINE_PATH 換成實際路徑。工具將執行此目錄下的建置與驗證程式。套件未附正式範本。

~~~text
python .agents/skills/osce-practice-coordinator/scripts/package_case.py examples/COM-001/case.json --engine ENGINE_PATH --out output/COM-001
~~~

Word 版使用五大部分、五欄計分表和形成性考官提示。檢核失敗會停止交付。逐一檢視任何 WARN，另用 Word 查看每一頁，尤其是考生報告、跨頁評分列及 SP 對白。完整任務對應表、來源及整體等第錨點見同版教師 Markdown。

### 審題時

依 [1.1 病例格式](../.agents/skills/osce-practice-coordinator/references/case-format.md) 核對子行為與錨點是否一致。程式能檢查編號、數量和對應，無法判斷臨床邏輯或同義行為是否重複。對話中的病人提問上限只影響實際受提示後才出現的對應表現。

每次修訂只改病例來源，再重匯出全部格式。勿將未完成的教師覆核、學生試跑或逐頁檢視標為完成。
