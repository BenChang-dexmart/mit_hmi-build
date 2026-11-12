"""Interface strings: Traditional Chinese source -> (Simplified Chinese, English). tests/test_hmi.py checks that
every T("...") in the HMI has a row here."""

TABLE: dict[str, tuple[str, str]] = {
    "送出{name} = {v}{u}？\n會一直維持到按「歸零」或任何停止。\n請確認軸周圍淨空。": (
        "发送{name} = {v}{u}？\n会一直维持到按「归零」或任何停止。\n请确认轴周围净空。",
        "Send {name} = {v}{u}?\nIt stays until Zero or any stop.\nMake sure the axis is clear.",
    ),
    "視窗開著並勾選「監聽」時才記錄；關閉視窗就停止記錄。": (
        "窗口开着并勾选「监听」时才记录；关闭窗口就停止记录。",
        "Frames are recorded only while this window is open and Listen is on; closing the window stops recording.",
    ),
    "送出 CiA402 Enable？\n模式 {mode}（{n}）；{limits}。\n安全窗口中心會記為目前位置。\n請確認軸周圍淨空。": (
        "发送 CiA402 Enable？\n模式 {mode}（{n}）；{limits}。\n安全窗口中心会记为当前位置。\n请确认轴周围净空。",
        "Send CiA402 Enable?\nMode {mode} ({n}); {limits}.\nThe present position becomes the safety window center.\nMake sure the axis is clear.",
    ),
    "速度上限 {v} inc/s": ("速度上限 {v} inc/s", "velocity cap {v} inc/s"),
    "加減速 {a} inc/s²": ("加减速 {a} inc/s²", "acceleration {a} inc/s²"),
    "Homing 速度 {s}／{z} inc/s": ("Homing 速度 {s}／{z} inc/s", "homing speeds {s} / {z} inc/s"),
    "沒有加減速（驅動器直接跟目標）": (
        "没有加减速（驱动器直接跟目标）",
        "no acceleration ramp (the drive follows the target directly)",
    ),
    "前一列失敗，未送出": ("前一列失败，未发送", "Not sent: an earlier row failed"),
    "未送出：{e}": ("未发送：{e}", "Not sent: {e}"),
    "Node {n} 已由另一個 Multi-Drive 視窗送過運轉指令：請先關閉那個視窗（會送 FREE）。": (
        "Node {n} 已由另一个 Multi-Drive 窗口发送过运转指令：请先关闭那个窗口（会发送 FREE）。",
        "Node {n} got a motion command from the other Multi-Drive window: close that window first (it sends FREE).",
    ),
    # CiA 402 modes
    "Homing 狀態": ("Homing 状态", "Homing status"),
    "斜坡移動（絕對位置，inc）": ("斜坡移动（绝对位置，inc）", "Ramp move (absolute position, inc)"),
    "原點復歸": ("原点复归", "Homing"),
    "Homing method（6098h）": ("Homing method（6098h）", "Homing method (6098h)"),
    "開始 Homing": ("开始 Homing", "Start homing"),
    "目標速度（60FFh）": ("目标速度（60FFh）", "Target velocity (60FFh)"),
    "目標速度 (inc/s)": ("目标速度 (inc/s)", "Target velocity (inc/s)"),
    "送出": ("发送", "Send"),
    "歸零": ("归零", "Zero"),
    "目標力矩（6071h）": ("目标力矩（6071h）", "Target torque (6071h)"),
    "目標力矩 (‰)": ("目标力矩 (‰)", "Target torque (‰)"),
    "力矩上限 (‰)": ("力矩上限 (‰)", "Torque cap (‰)"),
    "送出 CiA402 Enable？\n模式 {mode}（{n}）；速度上限 {v} inc/s；加減速 {a} inc/s²；力矩上限 {t}‰。\n安全窗口中心會記為目前位置。\n請確認軸周圍淨空。": (
        "发送 CiA402 Enable？\n模式 {mode}（{n}）；速度上限 {v} inc/s；加减速 {a} inc/s²；力矩上限 {t}‰。\n安全窗口中心会记为当前位置。\n请确认轴周围净空。",
        "Send CiA402 Enable?\nMode {mode} ({n}); velocity cap {v} inc/s; acceleration {a} inc/s²; torque cap {t}‰.\nThe present position becomes the safety window center.\nMake sure the axis is clear.",
    ),
    "已按停止：未送出。": ("已按停止：未发送。", "A stop was pressed: not sent."),
    "送出{name} = {v}{u}？\n請確認軸周圍淨空。": (
        "发送{name} = {v}{u}？\n请确认轴周围净空。",
        "Send {name} = {v}{u}?\nMake sure the axis is clear.",
    ),
    "已送出{name} = {v}{u}": ("已发送{name} = {v}{u}", "Sent {name} = {v}{u}"),
    "開始 Homing（method {n}）？\n只有 method 37 在實機跑過。\n請確認軸周圍淨空。": (
        "开始 Homing（method {n}）？\n只有 method 37 在实机跑过。\n请确认轴周围净空。",
        "Start homing (method {n})?\nOnly method 37 has run on hardware.\nMake sure the axis is clear.",
    ),
    "CSP 需要速度上限 vmax ≥ 100 inc/s（每 10 ms 至少 1 inc）。": (
        "CSP 需要速度上限 vmax ≥ 100 inc/s（每 10 ms 至少 1 inc）。",
        "CSP needs a velocity cap vmax ≥ 100 inc/s (at least 1 inc per 10 ms).",
    ),
    "CSP 斜坡移動到 {t} inc？每 10 ms 一步 {s} inc，每步送 SYNC。\n{off}\n請確認軸周圍淨空。": (
        "CSP 斜坡移动到 {t} inc？每 10 ms 一步 {s} inc，每步发送 SYNC。\n{off}\n请确认轴周围净空。",
        "CSP ramp to {t} inc? One step of {s} inc every 10 ms, with a SYNC after each.\n{off}\nMake sure the axis is clear.",
    ),
    # Mini-Master
    "只能送 SDO 讀取請求（600h+Node，第一個位元組 40）、MIT FD，以及已準備的 Multi-Drive／Lite FREE、ISTOP。其他幀可能讓馬達運轉，不送出。": (
        "只能送 SDO 读取请求（600h+Node，第一个字节 40）、MIT FD，以及已准备的 Multi-Drive／Lite FREE、ISTOP。其他帧可能让马达运转，不送出。",
        "Only an SDO read request (600h+node, first byte 40), MIT FD, and FREE or ISTOP to a prepared Multi-Drive / Lite drive can be sent. Other frames can make a motor run; not sent.",
    ),
    "格式要像 603#4000100000000000（ID#資料，16 進位）": (
        "格式要像 603#4000100000000000（ID#数据，16 进制）",
        "Use the form 603#4000100000000000 (ID#data, hex)",
    ),
    "資料的 16 進位位數要是偶數": (
        "数据的 16 进制位数要是偶数",
        "The hex data needs an even number of digits",
    ),
    "SDO 讀取 Node {n}": ("SDO 读取 Node {n}", "SDO read node {n}"),
    "FD 只能送給已連線、可用 MIT 的 Node": (
        "FD 只能送给已连线、可用 MIT 的 Node",
        "FD goes only to a connected node that can run MIT",
    ),
    "MIT FD（Node {n}）": ("MIT FD（Node {n}）", "MIT FD (node {n})"),
    "已記錄 {n} 幀": ("已记录 {n} 帧", "{n} frames recorded"),
    "存檔…": ("存档…", "Save…"),
    "已送出：{w}": ("已送出：{w}", "Sent: {w}"),
    "cansend 格式，例如 603#4000100000000000。只送不會讓馬達運轉的幀：SDO 讀取、FD、FREE／ISTOP。": (
        "cansend 格式，例如 603#4000100000000000。只送不会让马达运转的帧：SDO 读取、FD、FREE／ISTOP。",
        "cansend form, e.g. 603#4000100000000000. Only frames that cannot make a motor run are sent: SDO read, FD, FREE/ISTOP.",
    ),
    "監聽": ("监听", "Listen"),
    "{w}：回覆 {r}": ("{w}：回复 {r}", "{w}: reply {r}"),
    # Multi-Drive / Lite windows
    "ISTOP（立即停止）": ("ISTOP（立即停止）", "ISTOP (immediate stop)"),
    "FREE（自由停止）": ("FREE（自由停止）", "FREE (coast stop)"),
    "SVON（伺服開啟）": ("SVON（伺服开启）", "SVON (servo on)"),
    "SVOFF（伺服關閉）": ("SVOFF（伺服关闭）", "SVOFF (servo off)"),
    "ALM-RST（警報重置）": ("ALM-RST（警报重置）", "ALM-RST (alarm reset)"),
    "BRAKE（剎車）": ("BRAKE（刹车）", "BRAKE"),
    "JG（速度運轉）": ("JG（速度运转）", "JG (jog at speed)"),
    "IMR（中斷移動）": ("IMR（中断移动）", "IMR (interrupt move)"),
    "CS（設定目前位置）": ("CS（设定目前位置）", "CS (set current position)"),
    "CMR（相對移動）": ("CMR（相对移动）", "CMR (relative move)"),
    "CMA（絕對移動）": ("CMA（绝对移动）", "CMA (absolute move)"),
    "SO（設定原點，OMS1）": ("SO（设定原点，OMS1）", "SO (set origin, OMS1)"),
    "NULL（無動作）": ("NULL（无动作）", "NULL (no action)"),
    "{w} 要是 {lo} ~ {hi} 的整數（目前：「{v}」）": (
        "{w} 要是 {lo} ~ {hi} 的整数（目前：「{v}」）",
        '{w} must be an integer from {lo} to {hi} (now: "{v}")',
    ),
    "{w}：請選 SubID": ("{w}：请选 SubID", "{w}: pick a SubID"),
    "Data 是 JG 的轉速（Duty 模式為 0.1 %）或 NET-IO 的位元；其他指令 Data 要是 0。": (
        "Data 是 JG 的转速（Duty 模式为 0.1 %）或 NET-IO 的位元；其他指令 Data 要是 0。",
        "Data is the JG speed (0.1 % in Duty mode) or the NET-IO bits; other commands need Data 0.",
    ),
    "JG：Data1 = 0、Data2 = 轉速；IMR／CMR／CMA／CS／SO：Data1 = 位置 High、Data2 = 位置 Low；NET-IO：Data2 = 位元；其他指令 Data 要是 0。不勾 Echo = 指令碼加 100，驅動器不回傳。": (
        "JG：Data1 = 0、Data2 = 转速；IMR／CMR／CMA／CS／SO：Data1 = 位置 High、Data2 = 位置 Low；NET-IO：Data2 = 位元；其他指令 Data 要是 0。不勾 Echo = 指令码加 100，驱动器不回传。",
        "JG: Data1 = 0, Data2 = speed; IMR/CMR/CMA/CS/SO: Data1 = position high word, Data2 = low word; NET-IO: Data2 = bits; other commands need Data 0. Echo unticked = command code + 100, the drive does not answer.",
    ),
    "傳送（Sent Data）": ("传送（Sent Data）", "Sent data"),
    "接收（Received Data）": ("接收（Received Data）", "Received data"),
    "{w}：{c} 不是 Multi-Drive Lite 指令": (
        "{w}：{c} 不是 Multi-Drive Lite 指令",
        "{w}: {c} is not a Multi-Drive Lite command",
    ),
    "{w} Data2 要是 -32768 ~ 32767 的整數（目前：「{v}」）": (
        "{w} Data2 要是 -32768 ~ 32767 的整数（目前：「{v}」）",
        '{w} Data2 must be an integer from -32768 to 32767 (now: "{v}")',
    ),
    "Step 1：驅動器數量": ("Step 1：驱动器数量", "Step 1: number of drives"),
    "Step 2：個別驅動器指令": ("Step 2：个别驱动器指令", "Step 2: command per drive"),
    "同一個 SubID 選了兩次": ("同一个 SubID 选了两次", "The same SubID is picked twice"),
    "{w}：{c} 的 Data1 要是 0": ("{w}：{c} 的 Data1 要是 0", "{w}: {c} needs Data1 0"),
    "{w}：{c} 的 Data 要是 0": ("{w}：{c} 的 Data 要是 0", "{w}: {c} needs Data 0"),
    "JG 速度上限": ("JG 速度上限", "JG speed limit"),
    "以下指令可能讓馬達運轉：\n{l}\n\n請確認軸周圍淨空。": (
        "以下指令可能让马达运转：\n{l}\n\n请确认轴周围净空。",
        "These commands can make motors run:\n{l}\n\nMake sure the axes are clear.",
    ),
    "全部 ISTOP": ("全部 ISTOP", "ISTOP all"),
    "r/min（Lite Duty：0.1 %）\n沒填不能送 JG": (
        "r/min（Lite Duty：0.1 %）\n没填不能送 JG",
        "r/min (Lite Duty: 0.1 %)\nJG needs it",
    ),
    "傳送指令": ("传送指令", "Send commands"),
    "Node {n}：JG {v} 超過速度上限 {m}": (
        "Node {n}：JG {v} 超过速度上限 {m}",
        "Node {n}: JG {v} exceeds the speed limit {m}",
    ),
    "已按停止": ("已按停止", "Stop pressed"),
    "無回應：{e}": ("无回应：{e}", "No answer: {e}"),
    "已按停止，未送出": ("已按停止，未送出", "Stop pressed: not sent"),
    # keypad bit row
    "Bit（勾選＝1）": ("Bit（勾选＝1）", "Bits (ticked = 1)"),
    # MIT ready line
    "重新檢查": ("重新检查", "Check again"),
    "運轉中：連續送出 MIT": ("运转中：连续送出 MIT", "Running: streaming MIT"),
    "Enable 中…": ("Enable 中…", "Enabling…"),
    "已 Enable，未連續送出": ("已 Enable，未连续送出", "Enabled, not streaming"),
    "看門狗已送 FD：要再 Enable 才能送出": (
        "看门狗已送 FD：要再 Enable 才能送出",
        "Watchdog sent FD: Enable again to send",
    ),
    "未就緒：{e}": ("未就绪：{e}", "Not ready: {e}"),
    "檢查中…": ("检查中…", "Checking…"),
    "參數已變更，按「重新檢查」或直接 Enable": (
        "参数已变更，按「重新检查」或直接 Enable",
        "Parameters changed: press Check again, or Enable",
    ),
    "就緒：按 Enable 開始。範圍 P ±{p}  V ±{v}  T ±{t}": (
        "就绪：按 Enable 开始。范围 P ±{p}  V ±{v}  T ±{t}",
        "Ready: press Enable to start. Range P ±{p}  V ±{v}  T ±{t}",
    ),
    "請先按 Enable": ("请先按 Enable", "Press Enable first"),
    # CiA 402 window
    "已寫入 {w} 列，相同略過 {u} 列，未執行 {n} 列。": (
        "已写入 {w} 列，相同略过 {u} 列，未执行 {n} 列。",
        "Written {w} rows, {u} unchanged, {n} not run.",
    ),
    "寫入失敗": ("写入失败", "Write failed"),
    "模式": ("模式", "Mode"),
    "驅動器狀態（約 0.2 秒讀取一次）": (
        "驱动器状态（约 0.2 秒读取一次）",
        "Drive state (read about every 0.2 s)",
    ),
    "CiA402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換模式。": (
        "CiA402 仍启用或有指令未完成，请先按 Disable Voltage 再切换模式。",
        "CiA402 is still enabled or a command is pending. Press Disable Voltage before changing the mode.",
    ),
    "CiA 402 控制": ("CiA 402 控制", "CiA 402 control"),
    "PP 位置（Profile Position）": ("PP 位置（Profile Position）", "PP position (Profile Position)"),
    "PV 速度（Profile Velocity）": ("PV 速度（Profile Velocity）", "PV velocity (Profile Velocity)"),
    "Homing 原點復歸": ("Homing 原点复归", "Homing"),
    "CSP 週期位置": ("CSP 周期位置", "CSP cyclic position"),
    "CSV 週期速度": ("CSV 周期速度", "CSV cyclic velocity"),
    # start-up auto connect
    "自動偵測轉接器與 Node…": ("自动侦测转接器与 Node…", "Detecting adapter and nodes…"),
    "自動連線失敗：{e}": ("自动连线失败：{e}", "Auto connect failed: {e}"),
    "自動連線已取消。": ("自动连线已取消。", "Auto connect cancelled."),
    "找不到轉接器。": ("找不到转接器。", "No adapter found."),
    "轉接器正常，但沒有 node 回應：檢查馬達電源、CAN 線、終端電阻與通道（README「連不上時」），再到 ⚙ 按「偵測通道與 Node」。": (
        "转接器正常，但没有 node 回应：检查马达电源、CAN 线、终端电阻与通道（README「连不上时」），再到 ⚙ 按「侦测通道与 Node」。",
        "Adapter OK but no node answers: check motor power, CAN cable, termination and channel (README), then scan again in ⚙.",
    ),
    # multi-motor
    "已按緊急停止，Node {n} 的 Net IO 沒有送出。": (
        "已按紧急停止，Node {n} 的 Net IO 没有送出。",
        "Emergency stop pressed: Node {n} Net IO not sent.",
    ),
    "無法讀取輸入功能（沒有對應的參數檔），不能送出。": (
        "无法读取输入功能（没有对应的参数档），不能送出。",
        "Input functions unknown (no matching parameter file); sending is disabled.",
    ),
    "參數 09-16 把部分輸入設成反向邏輯（不勾＝開啟），本視窗不支援，不能送出。": (
        "参数 09-16 把部分输入设成反向逻辑（不勾＝开启），本窗口不支援，不能送出。",
        "Parameter 09-16 inverts some inputs (unticked = on); this window does not support that, so sending is disabled.",
    ),
    "Node {n} 的輸入功能（09-01～09-16）在讀取後被改過，沒有送出；請按「重新讀取」。": (
        "Node {n} 的输入功能（09-01～09-16）在读取后被改过，没有送出；请按「重新读取」。",
        "Node {n} input functions (09-01..09-16) changed after the read; nothing was sent. Press Read again.",
    ),
    "勾選要開啟的功能，按「送出訊號」。紅字功能會讓馬達運轉；黃色＝尚未送出。": (
        "勾选要开启的功能，按「送出讯号」。红字功能会让马达运转；黄色＝尚未送出。",
        "Tick the functions to turn on and press Send. Red functions make the motor turn; yellow = not sent.",
    ),
    "送出訊號": ("送出讯号", "Send"),
    "全部取消": ("全部取消", "Cancel all"),
    "重新讀取": ("重新读取", "Read again"),
    "Node {n} 的 Net IO": ("Node {n} 的 Net IO", "Node {n} Net IO"),
    "其餘 {n} 個輸入未指定功能（參數 09-01～09-15 設為 0 = NC），勾選無作用。": (
        "其余 {n} 个输入未指定功能（参数 09-01～09-15 设为 0 = NC），勾选无作用。",
        "{n} more inputs have no function (09-01..09-15 = 0 = NC); ticking them does nothing.",
    ),
    "會讓馬達運轉：{f}": ("会让马达运转：{f}", "Makes the motor turn: {f}"),
    "Node {n}：送出訊號？\n開啟：{on}": ("Node {n}：送出讯号？\n开启：{on}", "Node {n}: send?\nOn: {on}"),
    "Node {n}：全部取消（全部關閉）？": (
        "Node {n}：全部取消（全部关闭）？",
        "Node {n}: turn everything off?",
    ),
    "請先讀取 Node {n} 的 Net IO。": ("请先读取 Node {n} 的 Net IO。", "Read Node {n}'s Net IO first."),
    "這個參數檔視窗綁定 Node {n}；目前軸已切換，請切回或重新開啟檔案。": (
        "这个参数档窗口绑定 Node {n}；目前轴已切换，请切回或重新开启档案。",
        "This file window belongs to Node {n}; the axis was switched. Switch back or reopen the file.",
    ),
    "多軸總覽": ("多轴总览", "All axes"),
    "韌體": ("固件", "Firmware"),
    "在線": ("在线", "Online"),
    "離線": ("离线", "Offline"),
    "馬達狀態": ("马达状态", "Motor state"),
    "報警": ("报警", "Alarm"),
    "電壓 (V)": ("电压 (V)", "Voltage (V)"),
    "心跳": ("心跳", "Heartbeat"),
    "唯讀；雙擊開單軸監視": ("只读；双击开单轴监视", "Read-only; double-click opens the axis monitor"),
    "Node {n} 監視": ("Node {n} 监视", "Node {n} monitor"),
    "偵測通道與 Node": ("侦测通道与 Node", "Detect channels and nodes"),
    "未啟用": ("未启用", "down"),
    "{old} 不在，改用 {new}。": ("{old} 不在，改用 {new}。", "{old} is gone; using {new}."),
    "找到 {n} 個通道": ("找到 {n} 个通道", "{n} channel(s) found"),
    "{c} 未啟用，請在終端機執行：": ("{c} 未启用，请在终端机执行：", "{c} is down; run in a terminal:"),
    "找不到 CAN 介面（/sys/class/net）。": (
        "找不到 CAN 接口（/sys/class/net）。",
        "No CAN interface found (/sys/class/net).",
    ),
    "找不到 gs_usb 轉接器：確認 USB 已插上，並用 Zadig 綁成 WinUSB 驅動。": (
        "找不到 gs_usb 转接器：确认 USB 已插上，并用 Zadig 绑成 WinUSB 驱动。",
        "No gs_usb adapter found: check the USB cable and bind the adapter to WinUSB with Zadig.",
    ),
    "例：6 或 1-4,6；MIT 只能用 1～15": (
        "例：6 或 1-4,6；MIT 只能用 1～15",
        "e.g. 6 or 1-4,6; MIT needs 1-15",
    ),
    "目前軸": ("目前轴", "Axis"),
    "（離線）": ("（离线）", "(offline)"),
    "Node {n} 離線，不能切換。": ("Node {n} 离线，不能切换。", "Node {n} is offline."),
    "MIT 控制執行中，請先停止再切換軸。": (
        "MIT 控制执行中，请先停止再切换轴。",
        "Stop MIT control before switching axes.",
    ),
    "緊急停止 (Esc)": ("紧急停止 (Esc)", "E-STOP (Esc)"),
    # status bar (A_HMI §1.4)
    "連接埠未開啟": ("连接埠未开启", "Port not open"),
    "連線正常": ("连线正常", "Fine"),
    "連線逾時": ("连线超时", "Time Out"),
    "資料錯誤": ("数据错误", "Frame Error"),
    "指令拒絕": ("指令拒绝", "CMD Deny"),
    "連線中斷": ("连线中断", "Link lost"),
    "拒絕執行": ("拒绝执行", "Refused"),
    # connection dialog
    "連線設定": ("连线设置", "Connection settings"),
    "連接埠": ("连接埠", "Port"),
    "通訊設定": ("通讯设置", "Communication"),
    "介面": ("接口", "Interface"),
    "通道": ("通道", "Channel"),
    "每秒傳輸位元": ("每秒传输位元", "Bitrate"),
    "通訊協議": ("通讯协议", "Protocol"),
    "型號": ("型号", "Model"),
    "取消": ("取消", "Cancel"),
    "數值錯誤：{e}": ("数值错误：{e}", "Invalid value: {e}"),
    # advanced
    "進階設定": ("进阶设置", "Advanced settings"),
    "SDO 逾時（秒，下次連線生效）": (
        "SDO 超时（秒，下次连线生效）",
        "SDO timeout (s, from the next connection)",
    ),
    "參數頁更新間隔（秒）": ("参数页更新间隔（秒）", "Parameter refresh interval (s)"),
    "監視資料更新間隔（ms）": ("监视数据更新间隔（ms）", "Monitor refresh interval (ms)"),
    "SDO 逾時要是 0.05～10 秒": ("SDO 超时必须是 0.05～10 秒", "The SDO timeout must be 0.05 to 10 s"),
    # toolbar and menus
    "連線": ("连线", "Connect"),
    "中斷連線": ("中断连线", "Disconnect"),
    "Net IO": ("Net IO", "Net IO"),
    "參數": ("参数", "Parameters"),
    "監視資料": ("监视数据", "Monitor"),
    "診斷": ("诊断", "Diagnosis"),
    "開啟檔案": ("打开文件", "Open file"),
    "參數另存為": ("参数另存为", "Save parameters as"),
    "離開": ("离开", "Exit"),
    "檔案": ("文件", "File"),
    "驅動器資料": ("驱动器数据", "Drive info"),
    "檢視": ("检视", "View"),
    "MIT 控制": ("MIT 控制", "MIT control"),
    "清除歷史紀錄": ("清除历史记录", "Clear history"),
    "Reset Drive（NMT Reset Node）": ("Reset Drive（NMT Reset Node）", "Reset Drive (NMT reset node)"),
    "工具": ("工具", "Tools"),
    "進階": ("进阶", "Advanced"),
    "語言": ("语言", "Language"),
    "人機版本資訊": ("人机版本信息", "About"),
    "匯出診斷包…": ("导出诊断包…", "Export diagnostics…"),
    "已存到 {p}": ("已存到 {p}", "Saved to {p}"),
    "程式錯誤": ("程序错误", "Program error"),
    "幫助": ("帮助", "Help"),
    "MIT 控制執行中，請先停止再切換語言。": (
        "MIT 控制执行中，请先停止再切换语言。",
        "MIT control is running: stop it before switching the language.",
    ),
    "未連線": ("未连线", "Not connected"),
    "請先連線": ("请先连线", "Connect first"),
    "{what} 失敗": ("{what} 失败", "{what} failed"),
    "錯誤": ("错误", "Error"),
    "連線中…": ("连线中…", "Connecting…"),
    "（可讀寫參數，不可控制）": ("（可读写参数，不可控制）", "(parameters read/write, no control)"),
    "可控制（MIT 等）：{v}": ("可控制（MIT 等）：{v}", "Control (MIT etc.): {v}"),
    "（無參數檔：只能原始讀取）": ("（无参数文件：只能原始读取）", "(no parameter file: raw reads only)"),
    "型號只在 device name 對不到時使用": (
        "型号只在 device name 对不上时使用",
        "The model is used only when the device name has no match",
    ),
    "識別讀取失敗：{e}": ("识别读取失败：{e}", "Identity read failed: {e}"),
    "參數檔資料夾問題：{e}": ("参数文件夹问题：{e}", "Parameter folder problem: {e}"),
    "參數檔來源：{p}": ("参数文件来源：{p}", "Parameter file source: {p}"),
    "外部參數檔資料夾：{d}": ("外部参数文件夹：{d}", "External parameter folder: {d}"),
    "（不存在）": ("（不存在）", "(does not exist)"),
    "型號來源：{s}": ("型号来源：{s}", "Model from: {s}"),
    "此韌體（{fw}）沒有對應的參數檔；把 A_HMI 的 .mdi2／.ddi2 放到 {d} 後重新連線": (
        "此固件（{fw}）没有对应的参数文件；把 A_HMI 的 .mdi2／.ddi2 放到 {d} 后重新连线",
        "No parameter file for this firmware ({fw}); put the A_HMI .mdi2/.ddi2 in {d} and reconnect",
    ),
    "沒有 .ddi2 資料檔：監視／診斷不可用": (
        "没有 .ddi2 数据文件：监视／诊断不可用",
        "No .ddi2 data file: monitor and diagnosis unavailable",
    ),
    "{v}\n介面依 A_HMI V3.00（UM-01-S0281）\n參數說明檔只有繁體中文版：參數、監視與診斷的名稱和說明以繁體中文顯示。": (
        "{v}\n界面依 A_HMI V3.00（UM-01-S0281）\n参数说明文件只有繁体中文版：参数、监视与诊断的名称和说明以繁体中文显示。",
        "{v}\nLayout after A_HMI V3.00 (UM-01-S0281)\nThe parameter description files exist in Traditional Chinese "
        "only: parameter, monitor and diagnosis names and descriptions are shown in Traditional Chinese.",
    ),
    "參數說明檔：{f}": ("参数说明文件：{f}", "Parameter file: {f}"),
    "無（只能原始讀寫）": ("无（只能原始读写）", "none (raw access only)"),
    "型號：{m}（峰值力矩 {t} Nm）": ("型号：{m}（峰值力矩 {t} Nm）", "Model: {m} (peak torque {t} Nm)"),
    "韌體已驗證：{v}": ("固件已验证：{v}", "Firmware verified: {v}"),
    "是": ("是", "yes"),
    "送出 Alarm Reset？\n解除後驅動器是否恢復運轉：UNKNOWN。\n通訊逾時（alarm 21）無法用此解除，需 Reset Drive。": (
        "送出 Alarm Reset？\n解除后驱动器是否恢复运转：UNKNOWN。\n通讯超时（alarm 21）无法用此解除，需 Reset Drive。",
        "Send Alarm Reset?\nWhether the drive resumes motion afterwards is UNKNOWN.\n"
        "A CAN timeout (alarm 21) is not cleared by this; use Reset Drive.",
    ),
    "送出 Configure？\nRAM 中生效方式為 C 的參數會生效（不會寫入 EEP）。": (
        "送出 Configure？\nRAM 中生效方式为 C 的参数会生效（不会写入 EEP）。",
        "Send Configure?\nRAM parameters with apply type C take effect (nothing is written to EEP).",
    ),
    "Configure 已送出": ("Configure 已送出", "Configure sent"),
    "NMT Reset Node：驅動器重新開機並放掉出力，RAM 回到 EEP 的值。繼續？": (
        "NMT Reset Node：驱动器重新开机并放掉出力，RAM 回到 EEP 的值。继续？",
        "NMT reset node: the drive restarts and releases torque; RAM reloads from EEP. Continue?",
    ),
    "緊急停止": ("紧急停止", "Emergency stop"),
    "FD 送出失敗：{e}\n請直接切斷電源。": (
        "FD 送出失败：{e}\n请直接切断电源。",
        "FD not sent: {e}\nCut the power.",
    ),
    "已送出停止（FD）": ("已送出停止（FD）", "Stop sent (FD)"),
    # parameters
    "說明": ("说明", "Description"),
    "寫入對象": ("写入对象", "Write to"),
    "數值": ("数值", "Value"),
    "預設值": ("默认值", "Default"),
    "最大值": ("最大值", "Max"),
    "最小值": ("最小值", "Min"),
    "範圍 {lo} ~ {hi}": ("范围 {lo} ~ {hi}", "Range {lo} … {hi}"),
    "{pid} 已寫入 {v}：生效方式 C，請按 C (Configure)": (
        "{pid} 已写入 {v}：生效方式 C，请按 C (Configure)",
        "{pid} = {v} written: apply type C, press C (Configure)",
    ),
    "{pid} 已寫入 {v}": ("{pid} 已写入 {v}", "{pid} = {v} written"),
    "寫入 {pid}": ("写入 {pid}", "Write {pid}"),
    "位址": ("地址", "Address"),
    "（生效方式 {a}）": ("（生效方式 {a}）", "(apply type {a})"),
    "A_HMI 參數檔": ("A_HMI 参数文件", "A_HMI parameter file"),
    "JSON 快照": ("JSON 快照", "JSON snapshot"),
    "讀取參數中，請稍候…": ("读取参数中，请稍候…", "Reading parameters, please wait…"),
    "完成\n{p}": ("完成\n{p}", "Done\n{p}"),
    "全部": ("全部", "All files"),
    "雙擊一列：只寫入該參數": ("双击一行：只写入该参数", "Double-click a row to write only that parameter"),
    "寫入驅動器": ("写入驱动器", "Write to drive"),
    "跟驅動器參數比較": ("跟驱动器参数比较", "Compare with drive"),
    "寫入 {pid}: 數值": ("写入 {pid}: 数值", "Write {pid}: value"),
    "Node {n}：確定要寫入 {v} ?": ("Node {n}：确定要写入 {v} ?", "Node {n}: write {v}?"),
    "進行中，請耐心等待…": ("进行中，请耐心等待…", "Working, please wait…"),
    "完成": ("完成", "Done"),
    "總共有 {n} 處不一樣": ("总共有 {n} 处不一样", "{n} differences in total"),
    "將參數檔寫入驅動器": ("将参数文件写入驱动器", "Write the parameter file to the drive"),
    "Node {n}：確定要執行?": ("Node {n}：确定要执行?", "Node {n}: go ahead?"),
    "參數檔的 09-19（Node ID）是 {v}，與 Node {n} 不同，不會寫入。": (
        "参数档的 09-19（Node ID）是 {v}，与 Node {n} 不同，不会写入。",
        "The file's 09-19 (node ID) is {v}, not Node {n}: it is not written.",
    ),
    "提示資訊": ("提示信息", "Information"),
    "完成!\n驅動器需要重新上電才會生效": (
        "完成!\n驱动器需要重新上电才会生效",
        "Done!\nPower-cycle the drive for the values to take effect",
    ),
    # monitor
    "監視項目": ("监视项目", "Data source"),
    "歷史紀錄": ("历史记录", "History"),
    "暫停更新": ("暂停更新", "Pause updates"),
    "雙擊項目可開圖表": ("双击项目可开图表", "Double-click an item for a chart"),
    "數據紀錄器": ("数据记录器", "Data logger"),
    "開始": ("开始", "Start"),
    "代碼": ("代码", "Code"),
    "項目": ("项目", "Item"),
    "讀 Dynamic 頁會寫 RAM 09-17（選頁）。繼續？": (
        "读 Dynamic 页会写 RAM 09-17（选页）。继续？",
        "Reading a Dynamic page writes RAM 09-17 (page select). Continue?",
    ),
    "已紀錄 {n} 筆": ("已记录 {n} 笔", "{n} samples logged"),
    "清除 Alarm、COM_Error 與 1003h 錯誤歷史？無法復原。": (
        "清除 Alarm、COM_Error 与 1003h 错误历史？无法复原。",
        "Clear the Alarm, COM_Error and 1003h error histories? This cannot be undone.",
    ),
    "歷史紀錄已清除": ("历史记录已清除", "History cleared"),
    "結束": ("结束", "Stop"),
    "紀錄中…": ("记录中…", "Logging…"),
    "已停止，共 {n} 筆": ("已停止，共 {n} 笔", "Stopped, {n} samples"),
    "從原點": ("从原点", "From origin"),
    "暫停": ("暂停", "Pause"),
    "清除": ("清除", "Clear"),
    "存圖": ("存图", "Save image"),
    "繼續": ("继续", "Resume"),
    # diagnosis
    "來源 / 參數": ("来源 / 参数", "Source / parameter"),
    "狀態 / 數值 / 功能": ("状态 / 数值 / 功能", "State / value / function"),
    "（雙擊可修改此參數）": ("（双击可修改此参数）", "(double-click to edit this parameter)"),
    # MIT
    "目前位置當目標": ("当前位置作目标", "Hold current position"),
    "開始連續送出": ("开始连续送出", "Start streaming"),
    "送一幀": ("送一帧", "Send one frame"),
    "目標（改動立即套用到連續送出）": (
        "目标（改动立即套用到连续送出）",
        "Target (changes apply to the stream at once)",
    ),
    "回饋": ("反馈", "Feedback"),
    "實機限制（PJI106，2026-10-06）：位置單位是輸出軸 rad，±12.5 rad 是硬限制（碰到會鎖住 error 6，只能 Reset Drive）；"
    "速度上限約 1.75 rad/s；回饋力矩約有 +0.3 Nm 偏移。看門狗 0.1 s：Enable 後自動連續送出；按停止連續送出，驅動器 0.1 s 後會被送 FD。": (
        "实机限制（PJI106，2026-10-06）：位置单位是输出轴 rad，±12.5 rad 是硬限制（碰到会锁住 error 6，只能 Reset Drive）；"
        "速度上限约 1.75 rad/s；反馈力矩约有 +0.3 Nm 偏移。看门狗 0.1 s：Enable 后自动连续送出；按停止连续送出，驱动器 0.1 s "
        "后会被送 FD。",
        "Measured limits (PJI106, 2026-10-06): position is output-shaft rad; ±12.5 rad is a hard limit (reaching it "
        "latches error 6, only Reset Drive clears it); speed tops out near 1.75 rad/s; torque feedback reads about "
        "+0.3 Nm high. Watchdog 0.1 s: Enable starts streaming at once; after Stop streaming the drive gets FD "
        "within 0.1 s.",
    ),
    "範圍 P ±{p}  V ±{v}  T ±{t}": ("范围 P ±{p}  V ±{v}  T ±{t}", "Range P ±{p}  V ±{v}  T ±{t}"),
    "送出 FC（進入 motor mode）並開始連續送出 MIT？\n目標位置會先設成目前位置；Kp {kp}、Kd {kd}、力矩 {tau} Nm。\n"
    "請確認軸周圍淨空。": (
        "送出 FC（进入 motor mode）并开始连续送出 MIT？\n目标位置会先设成当前位置；Kp {kp}、Kd {kd}、力矩 {tau} Nm。\n"
        "请确认轴周围净空。",
        "Send FC (enter motor mode) and start streaming MIT?\nThe target starts at the current position; "
        "Kp {kp}, Kd {kd}, torque {tau} Nm.\nMake sure the shaft is clear.",
    ),
    "停止連續送出": ("停止连续送出", "Stop streaming"),
    "把目前位置設為零點？\n實機確認：零點會永久保留（Reset Drive 後仍在）。請先 Disable。": (
        "把当前位置设为零点？\n实机确认：零点会永久保留（Reset Drive 后仍在）。请先 Disable。",
        "Make the current position zero?\nMeasured: the zero is permanent (it survives Reset Drive). "
        "Disable first.",
    ),
    "送出 MIT": ("送出 MIT", "Send MIT"),
    "請先 Prepare 或 Enable": ("请先 Prepare 或 Enable", "Prepare or Enable first"),
    "停止：{e}": ("停止：{e}", "Stopped: {e}"),
    "看門狗已送 FD": ("看门狗已送 FD", "watchdog sent FD"),
    "位置 rad": ("位置 rad", "Position rad"),
    "速度 rad/s": ("速度 rad/s", "Velocity rad/s"),
    "前饋力矩 Nm": ("前馈力矩 Nm", "Feed-forward Nm"),
    # Net IO
    "寫入 Net IO X": ("写入 Net IO X", "Write Net IO X"),
    "無": ("无", "none"),
    "寫入 Net IO": ("写入 Net IO", "Write Net IO"),
    # CiA 402 page (pages.Cia402Page): mock-tested only, not verified on hardware
    "CiA402": ("CiA402", "CiA402"),
    "CiA402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換軸。": (
        "CiA402 仍启用或有指令未完成，请先按 Disable Voltage 再切换轴。",
        "CiA402 is enabled or a command is pending: press Disable Voltage before switching axes.",
    ),
    "CiA402 仍啟用或有指令未完成，請先按 Disable Voltage 再切換語言。": (
        "CiA402 仍启用或有指令未完成，请先按 Disable Voltage 再切换语言。",
        "CiA402 is enabled or a command is pending: press Disable Voltage before changing the language.",
    ),
    "Prepare": ("Prepare", "Prepare"),
    "Enable": ("Enable", "Enable"),
    "Fault reset": ("Fault reset", "Fault reset"),
    "Halt": ("Halt", "Halt"),
    "Quick stop": ("Quick stop", "Quick stop"),
    "Disable Voltage": ("Disable Voltage", "Disable Voltage"),
    "Move": ("Move", "Move"),
    "CiA402 Enable": ("CiA402 Enable", "CiA402 Enable"),
    "CiA402 Move": ("CiA402 Move", "CiA402 Move"),
    "CiA402 已 Prepare：{s}": ("CiA402 已 Prepare：{s}", "CiA402 prepared: {s}"),
    "CiA402 已 Enable：安全窗口中心 {c} inc": (
        "CiA402 已 Enable：安全窗口中心 {c} inc",
        "CiA402 enabled: safety window center {c} inc",
    ),
    "已送出 {what}": ("已送出 {what}", "Sent: {what}"),
    "已送出移動到 {t} inc": ("已送出移动到 {t} inc", "Move to {t} inc sent"),
    "{what} 失敗：{e}": ("{what} 失败：{e}", "{what} failed: {e}"),
    "上一個 CiA402 指令還沒完成，請稍候。": (
        "上一个 CiA402 指令还没完成，请稍候。",
        "The previous CiA402 command has not finished; wait.",
    ),
    "CiA402 仍啟用：請先按 Disable Voltage。": (
        "CiA402 仍启用：请先按 Disable Voltage。",
        "CiA402 is enabled: press Disable Voltage first.",
    ),
    "請先 Prepare": ("请先 Prepare", "Prepare first"),
    "請先 Enable": ("请先 Enable", "Enable first"),
    "力矩（‰）：命令 6074h／實際 6077h／電流 6078h": (
        "力矩（‰）：命令 6074h／实际 6077h／电流 6078h",
        "Torque (‰): demand 6074h / actual 6077h / current 6078h",
    ),
    "目標沒有送達：已送出 Quick stop": (
        "目标没有送达：已发送 Quick stop",
        "The target was not delivered: Quick stop sent",
    ),
    "（位置 {p}）": ("（位置 {p}）", " (position {p})"),
    "Multi-Drive 視窗送過運轉指令或有指令未完成，請先關閉該視窗（會送 FREE）再切換語言。": (
        "Multi-Drive 窗口发送过运转指令或有指令未完成，请先关闭该窗口（会发送 FREE）再切换语言。",
        "A Multi-Drive window has sent a motion command or has a command pending: close it first (it sends FREE), then change the language.",
    ),
    "已實機驗收（PJI106）": ("已实机验收（PJI106）", "Accepted on hardware (PJI106)"),
    "PJI106 實機：+20000 inc 走完並亮目標到達。加減速太小（2000 inc/s²）時馬達不動。": (
        "PJI106 实机：+20000 inc 走完并亮目标到达。加减速太小（2000 inc/s²）时电机不动。",
        "PJI106 hardware: a +20000 inc move finished with target reached. With a small acceleration (2000 inc/s²) the motor does not move.",
    ),
    "PJI106 實機：2000 inc/s 會轉，歸零後停下。加減速太小（2000 inc/s²）時速度命令一直是 0。": (
        "PJI106 实机：2000 inc/s 会转，归零后停下。加减速太小（2000 inc/s²）时速度命令一直是 0。",
        "PJI106 hardware: 2000 inc/s turns the motor and a zero stops it. With a small acceleration (2000 inc/s²) the velocity demand stays 0.",
    ),
    "PJI106 實機：method 37 把目前位置設為 0，馬達不轉；其他 method 未測。": (
        "PJI106 实机：method 37 把当前位置设为 0，电机不转；其他 method 未测。",
        "PJI106 hardware: method 37 sets the current position to 0 without turning the motor; other methods are untested.",
    ),
    "驅動器在 CSP 沒有軌跡：本視窗每 10 ms 送一步 607Ah 再送 SYNC，一步最多 vmax × 10 ms。PJI106 實機：20000 inc 約 2.6 秒走完。": (
        "驱动器在 CSP 没有轨迹：本窗口每 10 ms 发送一步 607Ah 再发送 SYNC，一步最多 vmax × 10 ms。PJI106 实机：20000 inc 约 2.6 秒走完。",
        "The drive has no trajectory in CSP: this window sends one 607Ah step and a SYNC every 10 ms, at most vmax × 10 ms per step. PJI106 hardware: 20000 inc took about 2.6 s.",
    ),
    "PJI106 實機不送 SYNC 也會跟 60FFh；本視窗只寫一次目標速度。": (
        "PJI106 实机不发送 SYNC 也会跟 60FFh；本窗口只写一次目标速度。",
        "A PJI106 follows 60FFh without SYNC; this window writes the target velocity once.",
    ),
    "目標 {t} inc 超出安全窗口（中心 {c} ± {n} inc），未送出。目標是絕對位置，可填 {lo} ~ {hi}。": (
        "目标 {t} inc 超出安全窗口（中心 {c} ± {n} inc），未送出。目标是绝对位置，可填 {lo} ~ {hi}。",
        "Target {t} inc is outside the safety window (center {c} ± {n} inc); not sent. The target is an absolute position: {lo} to {hi}.",
    ),
    "已按停止：CiA402 沒有 Enable。": (
        "已按停止：CiA402 没有 Enable。",
        "Stop pressed: CiA402 was not enabled.",
    ),
    "已按停止：CiA402 沒有移動。": ("已按停止：CiA402 没有移动。", "Stop pressed: CiA402 did not move."),
    "目標 {t} inc 超出安全窗口，未送出。": (
        "目标 {t} inc 超出安全窗口，未送出。",
        "Target {t} inc is outside the safety window; not sent.",
    ),
    "尚未 Enable：沒有安全窗口中心，未送出。": (
        "尚未 Enable：没有安全窗口中心，未送出。",
        "Not enabled yet: no safety window center; not sent.",
    ),
    "目標位置 (inc)": ("目标位置 (inc)", "Target position (inc)"),
    "{name} 要是 {lo} ~ {hi} 之間的整數（目前：「{v}」），未送出。": (
        "{name} 要是 {lo} ~ {hi} 之间的整数（目前：「{v}」），未送出。",
        "{name} must be an integer from {lo} to {hi} (now: '{v}'); not sent.",
    ),
    "送出 CiA402 Enable？\n模式 PP（1）；速度上限 {v} inc/s；加減速 {a} inc/s²。\n安全窗口中心會記為目前位置。\n請確認軸周圍淨空。": (
        "送出 CiA402 Enable？\n模式 PP（1）；速度上限 {v} inc/s；加减速 {a} inc/s²。\n安全窗口中心会记为当前位置。\n请确认轴周围净空。",
        "Send CiA402 Enable?\nMode PP (1); velocity limit {v} inc/s; acceleration {a} inc/s².\n"
        "The safety window center is set to the current position.\nMake sure the shaft is clear.",
    ),
    "移動到 {t} inc？\n{off}\n安全窗口：{lo} ~ {hi} inc。\n請確認軸周圍淨空。": (
        "移动到 {t} inc？\n{off}\n安全窗口：{lo} ~ {hi} inc。\n请确认轴周围净空。",
        "Move to {t} inc?\n{off}\nSafety window: {lo} ~ {hi} inc.\nMake sure the shaft is clear.",
    ),
    "相對中心 {x} inc ≈ {y}°（估算，未驗證）": (
        "相对中心 {x} inc ≈ {y}°（估算，未验证）",
        "relative to center {x} inc ≈ {y}° (estimate, unverified)",
    ),
    "估算輸出角度": ("估算输出角度", "Estimated output angle"),
    "狀態": ("状态", "State"),
    "Statusword（6041h）": ("Statusword（6041h）", "Statusword (6041h)"),
    "Mode display（6061h）": ("Mode display（6061h）", "Mode display (6061h)"),
    "位置（6064h）": ("位置（6064h）", "Position (6064h)"),
    "目標到達（6041h bit 10）": ("目标到达（6041h bit 10）", "Target reached (6041h bit 10)"),
    "最後 EMCY": ("最后 EMCY", "Last EMCY"),
    "否": ("否", "no"),
    "驅動器狀態（每約 0.2 秒以 SDO 讀取）": (
        "驱动器状态（每约 0.2 秒以 SDO 读取）",
        "Drive state (read over SDO about every 0.2 s)",
    ),
    "移動（絕對位置，inc）": ("移动（绝对位置，inc）", "Move (absolute position, inc)"),
    "安全窗口 ±N (inc)": ("安全窗口 ±N (inc)", "Safety window ±N (inc)"),
    "速度上限 vmax (inc/s)": ("速度上限 vmax (inc/s)", "Velocity limit vmax (inc/s)"),
    "加減速 (inc/s²)": ("加减速 (inc/s²)", "Acceleration (inc/s²)"),
    "安全窗口中心 {c} inc（Enable 時記錄）": (
        "安全窗口中心 {c} inc（Enable 时记录）",
        "Safety window center {c} inc (recorded at Enable)",
    ),
    "尚未 Enable：沒有安全窗口中心": (
        "尚未 Enable：没有安全窗口中心",
        "Not enabled yet: no safety window center",
    ),
    "只做絕對位置移動（PP）；不允許相對移動（60F2h 參考 UNKNOWN）。Enable 時把目前位置記為安全窗口中心，之後只能移到中心 ± N inc 之內。": (
        "只做绝对位置移动（PP）；不允许相对移动（60F2h 参考 UNKNOWN）。Enable 时把当前位置记为安全窗口中心，之后只能移到中心 ± N inc 之内。",
        "Absolute profile-position moves only; relative moves are not allowed (60F2h reference UNKNOWN). "
        "Enable records the current position as the safety window center; moves stay within center ± N inc.",
    ),
    "N 1～50000（預設 500）；vmax 1～10000 inc/s（預設 1000）；加減速 1～1000000 inc/s²（預設 200000）。超出範圍會拒絕，不會自動截斷。Halt 後驅動器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。": (
        "N 1～50000（默认 500）；vmax 1～10000 inc/s（默认 1000）；加减速 1～1000000 inc/s²（默认 200000）。超出范围会拒绝，不会自动截断。Halt 后驱动器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。",
        "N 1..50000 (default 500); vmax 1..10000 inc/s (default 1000); acceleration 1..20000 inc/s² (default 2000). "
        "Out-of-range values are refused, never clamped. After Halt the drive stays operation enabled: press "
        "Disable Voltage before Enable.",
    ),
    "離線檢視（未連線）：參數檔": (
        "离线查看（未连接）：参数文件",
        "Offline view (not connected): parameter file",
    ),
    "內建": ("内置", "bundled"),
    "外部": ("外部", "external"),
    "數值與 Ram 顯示「？」；預設、最大、最小來自參數檔": (
        "数值与 Ram 显示「？」；默认、最大、最小来自参数文件",
        "Value and Ram show ?; default, max and min come from the file",
    ),
    "注意：驅動名稱 {d} 不在型號清單，型號取自連線設定：{m}（峰值力矩 {t} Nm）。型號選錯時力矩上限會錯。": (
        "注意：驱动名称 {d} 不在型号清单，型号取自连接设置：{m}（峰值力矩 {t} Nm）。型号选错时力矩上限会错。",
        "Note: device name {d} is not in the model list; the model comes from the connection settings: {m} "
        "(peak torque {t} Nm). A wrong model gives a wrong torque limit.",
    ),
    "（型號取自連線設定）": ("（型号取自连接设置）", "(model from connection settings)"),
    "此列來自 03／04 組目前使用的段落；對應規則尚未確認，請到參數分頁修改 03-xx／04-xx。": (
        "此列来自 03／04 组目前使用的段落；对应规则尚未确认，请到参数分页修改 03-xx／04-xx。",
        "This row comes from the 03/04 segment in use; the mapping is not confirmed yet, so edit 03-xx/04-xx "
        "on the Parameters tab.",
    ),
    "此項為量測值，無法修改。": (
        "此项为测量值，无法修改。",
        "This is a measured value and cannot be edited.",
    ),
    "不是參數編號（GG-II）：{v}": ("不是参数编号（GG-II）：{v}", "Not a parameter id (GG-II): {v}"),
    "型號不同": ("型号不同", "different model"),
    "韌體不同": ("固件不同", "different firmware"),
    "Node {n}：寫入 {w}、相同 {u}、未執行 {x}": (
        "Node {n}：写入 {w}、相同 {u}、未执行 {x}",
        "Node {n}: written {w}, unchanged {u}, not run {x}",
    ),
    "失敗：{e}": ("失败：{e}", "failed: {e}"),
    "讀回仍不同 {k} 列：": ("读回仍不同 {k} 行：", "{k} rows still differ after read-back: "),
    "讀回與來源相同": ("读回与来源相同", "read-back matches the source"),
    "備份：{p}": ("备份：{p}", "backup: {p}"),
    "參數複製到多顆馬達": ("参数复制到多台电机", "Copy parameters to several motors"),
    "參數複製到多顆馬達…": ("参数复制到多台电机…", "Copy parameters to several motors…"),
    "來源：Node {n}  {m}  {d}  {f}（讀取 EEP）": (
        "来源：Node {n}  {m}  {d}  {f}（读取 EEP）",
        "Source: Node {n}  {m}  {d}  {f} (EEP is read)",
    ),
    "目標馬達（可多選）": ("目标电机（可多选）", "Target motors (several allowed)"),
    "匯流排上沒有其他在線的馬達。": ("总线上没有其他在线的电机。", "No other motor is online on the bus."),
    "不複製": ("不复制", "Not copied"),
    "09-19 Node ID：一律不複製": ("09-19 Node ID：一律不复制", "09-19 Node ID: never copied"),
    "通訊設定 09-xx": ("通信设置 09-xx", "Communication settings 09-xx"),
    "其他參數（逗號分隔，例如 01-07, 05-02）：": (
        "其他参数（逗号分隔，例如 01-07, 05-02）：",
        "Other parameters (comma separated, e.g. 01-07, 05-02):",
    ),
    "寫入目標的 EEP，每顆先備份成 JSON。寫入後重新讀取並列出與來源不同的列。驅動器重新上電後才生效。": (
        "写入目标的 EEP，每台先备份成 JSON。写入后重新读取并列出与来源不同的行。驱动器重新上电后才生效。",
        "Writes the targets' EEP; each is backed up to JSON first. After writing, EEP is read again and rows that differ from the source are listed. Takes effect after a power cycle.",
    ),
    "開始複製": ("开始复制", "Start copy"),
    "關閉": ("关闭", "Close"),
    "參數複製": ("参数复制", "Parameter copy"),
    "請勾選目標馬達。": ("请勾选目标电机。", "Select at least one target motor."),
    "把 Node {s} 的 EEP 參數寫入 Node {t}？": (
        "把 Node {s} 的 EEP 参数写入 Node {t}？",
        "Write the EEP parameters of Node {s} to Node {t}?",
    ),
    "注意，下列目標與來源不同：": (
        "注意，下列目标与来源不同：",
        "Note: these targets differ from the source:",
    ),
    "Node {n}：已按緊急停止，未寫入": (
        "Node {n}：已按紧急停止，未写入",
        "Node {n}: emergency stop pressed, not written",
    ),
    "監視資料（另開視窗）": ("监视数据（另开窗口）", "Monitor (new window)"),
    "診斷（另開視窗）": ("诊断（另开窗口）", "Diagnosis (new window)"),
    "Node {n} 診斷": ("Node {n} 诊断", "Node {n} diagnosis"),
    "要修改請先把目前軸切換到 Node {n}。": (
        "要修改请先把当前轴切换到 Node {n}。",
        "To edit, switch the current axis to Node {n} first.",
    ),
    "偏移與校正類（參數名含 Offset 或校正，每顆馬達各自的值）：{p}": (
        "偏移与校正类（参数名含 Offset 或校正，每台电机各自的值）：{p}",
        "Offsets and calibration (name contains Offset or correction, per-motor values): {p}",
    ),
    "連線已變更，請重新開啟此視窗。": (
        "连接已变更，请重新打开此窗口。",
        "The connection changed; open this window again.",
    ),
    "備份失敗，未寫入：{e}": ("备份失败，未写入：{e}", "Backup failed, not written: {e}"),
    "讀回失敗：{e}": ("读回失败：{e}", "Read-back failed: {e}"),
    "讀取來源失敗，未寫入：{e}": (
        "读取来源失败，未写入：{e}",
        "Reading the source failed, nothing written: {e}",
    ),
    "型號未確認": ("型号未确认", "model not confirmed"),
    "離線檢視的參數檔是 {a}；Node {n} 用的是 {b}，已改用馬達的參數檔。": (
        "离线查看的参数文件是 {a}；Node {n} 用的是 {b}，已改用电机的参数文件。",
        "The offline view used {a}; Node {n} uses {b}, so the motor's file is shown now.",
    ),
    "離線，參數檔：{f}": ("离线，参数文件：{f}", "offline, parameter file: {f}"),
    "PT 力矩（斜坡）": (
        "PT 力矩（斜坡）",
        "PT torque (ramped)",
    ),
    "CST 力矩（直接）": (
        "CST 力矩（直接）",
        "CST torque (direct)",
    ),
    "標準 PT（6060h = 4）在 PJI106 不出力（6074h 一直是 0），本視窗改用 Basic Joint Control（6060h = −1，Kp = Ks = 0）送 6071h：單位是額定力矩的 0.1%（PJI106 實測 150 ≈ 1.46 Nm）。目標力矩由本視窗以 1000‰/s 斜坡加上去；速度接近上限時力矩自動減小。PJI106 實機（空載，50‰，速度上限 100000）：加速後穩在約 90000 inc/s，歸零後滑行約 60000 inc 停下。": (
        "标准 PT（6060h = 4）在 PJI106 不出力（6074h 一直是 0），本窗口改用 Basic Joint Control（6060h = −1，Kp = Ks = 0）发送 6071h：单位是额定力矩的 0.1%（PJI106 实测 150 ≈ 1.46 Nm）。目标力矩由本窗口以 1000‰/s 斜坡加上去；速度接近上限时力矩自动减小。PJI106 实机（空载，50‰，速度上限 100000）：加速后稳在约 90000 inc/s，归零后滑行约 60000 inc 停下。",
        "Standard PT (6060h = 4) gives no torque on the PJI106 (6074h stays 0), so this window sends 6071h in Basic Joint Control (6060h = −1, Kp = Ks = 0): the unit is 0.1% of the rated torque (PJI106 measured 150 ≈ 1.46 Nm). The window ramps the target torque at 1000‰/s, and reduces it as the speed nears the limit. PJI106 hardware (no load, 50‰, speed limit 100000): it settles near 90000 inc/s and coasts about 60000 inc after the zero.",
    ),
    "標準 CST（6060h = 10）在 PJI106 不出力，本視窗改用 Basic Joint Control（6060h = −1，Kp = Ks = 0）送 6071h：單位是額定力矩的 0.1%（PJI106 實測 150 ≈ 1.46 Nm）。目標力矩直接寫入，不加斜坡；速度接近上限時力矩自動減小。PJI106 實機（空載，50‰，速度上限 100000）：加速後穩在約 90000 inc/s，歸零後滑行約 60000 inc 停下。": (
        "标准 CST（6060h = 10）在 PJI106 不出力，本窗口改用 Basic Joint Control（6060h = −1，Kp = Ks = 0）发送 6071h：单位是额定力矩的 0.1%（PJI106 实测 150 ≈ 1.46 Nm）。目标力矩直接写入，不加斜坡；速度接近上限时力矩自动减小。PJI106 实机（空载，50‰，速度上限 100000）：加速后稳在约 90000 inc/s，归零后滑行约 60000 inc 停下。",
        "Standard CST (6060h = 10) gives no torque on the PJI106, so this window sends 6071h in Basic Joint Control (6060h = −1, Kp = Ks = 0): the unit is 0.1% of the rated torque (PJI106 measured 150 ≈ 1.46 Nm). The target torque is written directly with no ramp, and reduced as the speed nears the limit. PJI106 hardware (no load, 50‰, speed limit 100000): it settles near 90000 inc/s and coasts about 60000 inc after the zero.",
    ),
    "尚未在本視窗實機驗收": (
        "尚未在本窗口实机验收",
        "Not yet accepted on hardware in this window",
    ),
    "力矩模式速度上限 (inc/s)": (
        "力矩模式速度上限 (inc/s)",
        "Torque-mode speed limit (inc/s)",
    ),
    "型號沒有額定／峰值力矩：沒有力矩上限，不能 Enable PT／CST。": (
        "型号没有额定／峰值力矩：没有力矩上限，不能 Enable PT／CST。",
        "The model has no rated or peak torque: no torque cap, so PT/CST cannot be enabled.",
    ),
    "力矩上限 {t}‰（額定力矩的 0.1%）；速度上限 {v} inc/s；Kp = Ks = 0": (
        "力矩上限 {t}‰（额定力矩的 0.1%）；速度上限 {v} inc/s；Kp = Ks = 0",
        "torque cap {t}‰ (0.1% of the rated torque); speed limit {v} inc/s; Kp = Ks = 0",
    ),
    "目標力矩 {v}‰ 已結束並歸零": (
        "目标力矩 {v}‰ 已结束并归零",
        "Target torque {v}‰ ended and is back at 0",
    ),
    "目標力矩 {v}‰ 已結束並歸零：最高速度 {s} inc/s": (
        "目标力矩 {v}‰ 已结束并归零：最高速度 {s} inc/s",
        "Target torque {v}‰ ended and is back at 0: highest speed {s} inc/s",
    ),
    "速度 {s} inc/s 超過上限 {m} inc/s 的 1.5 倍：力矩已歸零，接著送出 Quick stop。": (
        "速度 {s} inc/s 超过上限 {m} inc/s 的 1.5 倍：力矩已归零，接着发送 Quick stop。",
        "Speed {s} inc/s is above 1.5 times the limit {m} inc/s: the torque is back at 0 and a Quick stop follows.",
    ),
    "輸入絕對位置，按 Move。目標必須在安全窗口內。": (
        "输入绝对位置，按 Move。目标必须在安全窗口内。",
        "Enter an absolute position and press Move. The target must be inside the safety window.",
    ),
    "輸入速度，按「送出」。按「歸零」或任何停止才會停。": (
        "输入速度，按「发送」。按「归零」或任何停止才会停。",
        "Enter a velocity and press Send. It stays until Zero or any stop.",
    ),
    "輸入力矩，按「送出」。力矩以斜坡加上去，按「歸零」才會停。100‰ = 額定力矩的 10%。": (
        "输入力矩，按「发送」。力矩以斜坡加上去，按「归零」才会停。100‰ = 额定力矩的 10%。",
        "Enter a torque and press Send. It ramps up and stays until Zero. 100‰ = 10% of the rated torque.",
    ),
    "輸入 method，按「開始 Homing」。37：把目前位置設為 0，馬達不轉。": (
        "输入 method，按「开始 Homing」。37：把当前位置设为 0，电机不转。",
        "Enter a method and press Start Homing. 37 sets the present position to 0; the motor does not turn.",
    ),
    "輸入絕對位置，按 Move。程式分小步走到目標，目標必須在安全窗口內。": (
        "输入绝对位置，按 Move。程序分小步走到目标，目标必须在安全窗口内。",
        "Enter an absolute position and press Move. The program steps to the target, which must be inside the safety window.",
    ),
    "輸入速度，按「送出」。沒有加減速，按「歸零」或任何停止才會停。": (
        "输入速度，按「发送」。没有加减速，按「归零」或任何停止才会停。",
        "Enter a velocity and press Send. There is no ramp; it stays until Zero or any stop.",
    ),
    "輸入力矩，按「送出」。力矩直接給，按「歸零」才會停。100‰ = 額定力矩的 10%。": (
        "输入力矩，按「发送」。力矩直接给，按「归零」才会停。100‰ = 额定力矩的 10%。",
        "Enter a torque and press Send. It is applied at once and stays until Zero. 100‰ = 10% of the rated torque.",
    ),
    "限制（Enable 時套用）": (
        "限制（Enable 时套用）",
        "Limits (applied by Enable)",
    ),
    "已送過停止：請先按 Disable Voltage 再 Enable，才能送出力矩。": (
        "已发送过停止：请先按 Disable Voltage 再 Enable，才能发送力矩。",
        "A stop was sent: press Disable Voltage, then Enable, before sending a torque.",
    ),
    "實機紀錄": (
        "实机记录",
        "Bench record",
    ),
    "注意事項": (
        "注意事项",
        "Notes",
    ),
    "只做絕對位置移動；不允許相對移動（60F2h 參考 UNKNOWN）。": (
        "只做绝对位置移动；不允许相对移动（60F2h 参考 UNKNOWN）。",
        "Absolute moves only; relative moves are not allowed (the 60F2h reference is UNKNOWN).",
    ),
    "Enable 時把目前位置記為安全窗口中心，之後只能移到中心 ± N inc 之內。": (
        "Enable 时把当前位置记为安全窗口中心，之后只能移到中心 ± N inc 之内。",
        "Enable records the present position as the safety window center; moves stay within center ± N inc.",
    ),
    "目標會一直維持，直到按「歸零」或任何停止。": (
        "目标会一直维持，直到按「归零」或任何停止。",
        "The target stays until Zero or any stop.",
    ),
    "速度到「力矩模式速度上限」的一半開始減力矩，到上限時力矩為 0；超過 1.5 倍時歸零並送 Quick stop。": (
        "速度到「力矩模式速度上限」的一半开始减力矩，到上限时力矩为 0；超过 1.5 倍时归零并发送 Quick stop。",
        "The torque is reduced from half the torque-mode speed limit and is 0 at the limit; above 1.5 times the limit it is zeroed and a Quick stop is sent.",
    ),
    "限速由本程式執行：程式關閉或 CAN 斷線時，驅動器會保持最後的力矩。": (
        "限速由本程序执行：程序关闭或 CAN 断线时，驱动器会保持最后的力矩。",
        "This program does the speed limiting: if it closes or CAN is lost, the drive keeps the last torque.",
    ),
    "Enable 時 Kp／Ks（參數 07-21、07-22）必須是 0，否則拒絕。": (
        "Enable 时 Kp／Ks（参数 07-21、07-22）必须是 0，否则拒绝。",
        "Enable is refused unless Kp and Ks (parameters 07-21, 07-22) are 0.",
    ),
    "限制欄位超出範圍會拒絕，不會自動截斷。": (
        "限制栏位超出范围会拒绝，不会自动截断。",
        "A limit out of range is refused, never clipped.",
    ),
    "Halt 後驅動器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。": (
        "Halt 后驱动器仍是 operation enabled：要先按 Disable Voltage，才能再 Enable。",
        "After Halt the drive is still operation enabled: press Disable Voltage before the next Enable.",
    ),
    "估算輸出角度假設 {inc} inc/馬達圈、減速比 {gear}，未驗證。": (
        "估算输出角度假设 {inc} inc/电机圈、减速比 {gear}，未验证。",
        "The output angle estimate assumes {inc} inc per motor revolution and gear ratio {gear}; unverified.",
    ),
}
