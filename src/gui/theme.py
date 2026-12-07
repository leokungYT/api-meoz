# -*- coding: utf-8 -*-
from typing import Dict

_MODE_NAMES: Dict[str, tuple] = {
    "bot_re_gen":                      ("รีไอดี & สร้าง ⬆️",                  "ReID & Create ⬆️"),
    "bot_gen2":                        ("สร้างไอดีเร็ว",                        "Fast Create ID"),
    "loginfast":                       ("ล็อคอินไว",                            "Fast Login"),
    "login_Mshop":                     ("แลกตั๋วแต้มเขียว",                     "Exchange Green Points"),
    "login_to_stop":                   ("ตัวช่วยล็อคอิน",                       "Login Helper"),
    "login_take":                      ("ล็อคอินรับของจดหมาย",                  "Login Get Mail"),
    "login_takepass":                  ("ล็อคอินรับของในพาส",                   "Login Get Pass"),
    "login_7day":                      ("ล็อคอินรับของใน 7day",                 "Login Get 7day"),
    "login_fast_pic":                  ("ล็อคอินส่งภาพไปดิส 📸",               "Login Send Pic 📸"),
    "autostart2":                      ("Autosetup mumu",                        "Autosetup mumu"),
    "login_to_random":                 ("สุ่มตัวทั่วไป ⬆️",                     "Random General ⬆️"),
    "login_random_7day":               ("สุ่มตัว & รับตั๋วใน 7Days ⬆️",         "Random & 7Days ⬆️"),
    "login_random_Count":              ("สุ่มตัวตามจำนวนรอบ ⬆️",               "Random by Count ⬆️"),
    "login_random_count_oneRanger":    ("สุ่มตัว & เจอ 1 ตัวหยุด ⬆️",          "Random 1-Stop ⬆️"),
    "login_to_random_Mshop_count":     ("แลกแต้มเขียว + สุ่มตัวตามที่ตั้ง ⬆️", "Green+Random ⬆️"),
    "Login_GearRandom_normal":         ("สุ่มเกียร์ธรรมดา",                    "Gear Random"),
    "login_randomGear_takepass":       ("พาสแล้วสุ่มเกียร์",                    "Pass+Gear Random"),
    "login_randomGear_takepass_Count": ("พาสสุ่มเกียร์ & ตามจำนวน",             "Pass+Gear Count"),
    "Login_GearRandom_Count":          ("สุ่มเกียร์ตามจำนวน",                   "Gear Random Count"),
    "Login_GearRandom_Count_200R":     ("สุ่มเกียร์ 200 บี้ & ตามจำนวน",        "Gear 200R Count"),
    "loginR_play30_100_150":           ("เล่นด่าน 30 100 150",                   "Play stage 30 100 150"),
    "loginfast_play30_100_150":        ("เล่นด่าน 30 100 150",                   "Play stage 30 100 150"),
    "change_uid":                      ("เพิ่ม UID ลงในไฟล์",                   "Add UID to File"),
    "login_plays1":                    ("เล่นเกม ด่าน1",                   "Play stage 1"),
    "login_take_PVPBOX":               ("รับกล่องเขียวPVP",                   "login Take PVPBOX"),
    "loginfastv2":                     ("ล็อคอินไวมาก [ไก่ตั๋ว]",              "Fast Login V2"),
    "stopplay150":                     ("ฟีเจอร์เสริม SATO",                    "SATO helper"),
    "checkRuby_Tricket":               ("เช็คตั๋วบี้ บันทึกลงในไฟล์",           "Check Tickets & Ruby"),
}

# Category (BOT_MENU key) → English heading. Kept separate from BOT_MENU so the
# stored mode value and the Thai menu structure stay untouched.
_CAT_NAMES: Dict[str, str] = {
    "รีไอดี & เจนไอดี":     "ReID & Generate",
    "ล็อคอินอัตโนมัติ lv3": "Auto Login lv3",
    "สุ่มตัว lv3":          "Random Hero lv3",
    "สุ่มเกียร์ lv3":       "Random Gear lv3",
    "ล็อคอินไก่บี้":        "Chicken Bie Login",
    "เครื่องมือเสริม":      "Extra Tools",
}

def _cat_display(cat_value: str, lang: str = "th") -> str:
    if not cat_value:
        return "-"
    if lang == "th":
        return cat_value
    return _CAT_NAMES.get(cat_value, cat_value)

def _mode_display(mode_value: str, lang: str = "th") -> str:
    if not mode_value or mode_value == "-":
        return "-"
    entry = _MODE_NAMES.get(mode_value)
    if entry:
        return entry[0] if lang == "th" else entry[1]
    return mode_value   # fallback: แสดง value เดิม

BOT_MENU = {
    "รีไอดี & เจนไอดี": [
        ("รีไอดี & สร้าง ⬆️",   "bot_re_gen"),
        ("สร้างไอดีเร็ว",         "bot_gen2"),
    ],
    "ล็อคอินอัตโนมัติ lv3": [
        ("ล็อคอินไว",                 "loginfast"),
        ("ล็อคอินไวมาก [ไก่ตั๋ว]",       "loginfastv2"),
        ("แลกตั๋วแต้มเขียว",           "login_Mshop"),
        ("ตัวช่วยล็อคอิน",             "login_to_stop"),
        ("ล็อคอินรับของจดหมาย",        "login_take"),
        ("ล็อคอินรับของในพาส",          "login_takepass"),
        ("ล็อคอินรับของใน 7day",        "login_7day"),
        ("ล็อคอินส่งภาพไปดิส 📸",       "login_fast_pic"),
    ],
    "สุ่มตัว lv3": [
        ("สุ่มตัวทั่วไป ⬆️",                    "login_to_random"),
        ("สุ่มตัวตามจำนวนรอบ ⬆️",               "login_random_Count"),
        ("แลกแต้มเขียว + สุ่มตัวตามที่ตั้ง ⬆️",   "login_to_random_Mshop_count"),
        ("สุ่มตัว & รับตั๋วใน 7Days + สุ่มตัวตามที่ตั้ง ⬆️",         "login_random_7day"),
        ("สุ่มตัว & เจอ 1 ตัวหยุด & สุ่มตัวตามที่ตั้ง⬆️",           "login_random_count_oneRanger"),
    ],
    "สุ่มเกียร์ lv3": [
        ("สุ่มเกียร์ธรรมดา",             "Login_GearRandom_normal"),
        ("พาสแล้วสุ่มเกียร์",             "login_randomGear_takepass"),
        ("สุ่มเกียร์ตามจำนวน",            "Login_GearRandom_Count"),
        ("พาสสุ่มเกียร์ & ตามจำนวน",      "login_randomGear_takepass_Count"),
        # ("สุ่มเกียร์ 200 บี้ & ตามจำนวน", "Login_GearRandom_Count_200R"),
    ],
    "ล็อคอินไก่บี้": [
        ("ล็อคอินไว",                 "loginfast"),
        ("ล็อคอินไวมาก [ไก่ตั๋ว]",       "loginfastv2"),
        ("แลกตั๋วแต้มเขียว",           "login_Mshop"),
        ("ล็อคอินรับของจดหมาย",        "login_take"),
        ("ล็อคอินรับของในพาส",          "login_takepass"),
        ("ล็อคอินรับของใน 7day",        "login_7day"),
        ("เล่นด่าน 30 100 150",         "loginfast_play30_100_150"),
    ],
    "เครื่องมือเสริม": [
        ("เพิ่ม UID ลงในไฟล์", "change_uid"),
        # ("เช็คตั๋วบี้ บันทึกลงในไฟล์", "checkRuby_Tricket"),
        ("ฟีเจอร์เสริม SATO", "stopplay150"),
        ("รับกล่องเขียวPVP", "login_take_PVPBOX"),
        ("ลบไอดี", "login_plays1"),
        ("เล่นด่าน 30 100 150", "loginR_play30_100_150"),
    ],
}

STRINGS = {
    "th": {
        # Header
        "lang_btn":       "EN",
        # Field labels
        # Buttons
        # Validation
        "fill_all":       "กรุณากรอกข้อมูลให้ครบ",
        # Main tabs
        "tab_dashboard":  "แดชบอร์ด",
        "tab_config":     "ตั้งค่า",
        "tab_url":        "ลิงก์ URL",
        "tab_proxy":      "Proxy",
        "tab_log":        "ประวัติ",
        "tab_schedule":   "ตั้งเวลา",
        # Dashboard controls
        "category":       "หมวดหมู่ :",
        "mode_lbl":       "โหมด :",
        "start_sel":      "▶  เริ่ม (เลือก)",
        "stop_sel":       "■  หยุด (เลือก)",
        "start_all":      "▶▶ เริ่มทั้งหมด",
        "stop_all":       "■■ หยุดทั้งหมด",
        "sel_all":        "☑ เลือกทั้งหมด",
        "desel":          "☐ ยกเลิกการเลือก",
        # Stats
        "stat_devices":   "อุปกรณ์ :",
        "stat_running":   "ทำงาน :",
        "stat_selected":  "เลือกอยู่ :",
        "stat_heroes":    "เจอตัว :",
        "stat_gears":     "เจอเกียร์ :",
        # Table headers
        "col_check":      "✓",
        "col_no":         "#",
        "col_serial":     "Serial",
        "col_status":     "สถานะ",
        "col_mode":       "โหมด",
        "col_stage":      "ขั้นตอน / Stage",
        "col_action":     "กำลังทำ",
        # Status text
        "status_run":     "● ทำงาน",
        "status_stop":    "○ หยุด",
        # Status bar counters
        "sb_run":         "รัน",
        "sb_stop":        "หยุด",
        "sb_no_device":   "ไม่พบ Device",
        "sb_cards":       "⊞ Cards",
        "sb_list":        "☰ List",
        # Warnings
        "no_sel_warn":    "กรุณาเลือก device ก่อน",
        "no_sel_title":   "ยังไม่ได้เลือก",
        # Editor
        "save_btn":       "บันทึก",
        "reload_btn":     "โหลดใหม่",
        "refresh_btn":    "รีเฟรช",
        "saved_ok":       "บันทึกสำเร็จ",
        "no_log":         "(ยังไม่มี log)\n",
        # Loading states
        "loading":        "กำลังดำเนินการ...",
        # Preset
        "preset_lbl":     "Preset :",
        "preset_load":    "📥 Load",
        "preset_save":    "💾 Save As",
        "preset_del":     "🗑 ลบ",
        # Schedule
        "sched_start_lbl": "▶  เริ่มบอทอัตโนมัติ",
        "sched_stop_lbl":  "■  หยุดบอทอัตโนมัติ",
        "sched_enable":    "เปิดใช้งาน",
        "sched_time_lbl":  "เวลาที่กำหนด",
        "sched_mode_lbl":  "โหมดที่รัน",
        "sched_save":      "💾 บันทึกตาราง",
        "sched_no_active": "ไม่มีตารางที่ใช้งาน",
        "stats_reset":     "↺ Reset",
    },
    "en": {
        # Header
        "lang_btn":       "TH",
        # Login modes
        # Field labels
        # Buttons
        # Validation
        "fill_all":       "Please fill in all fields",
        # Main tabs
        "tab_dashboard":  "DASHBOARD",
        "tab_config":     "CONFIG",
        "tab_url":        "URL",
        "tab_proxy":      "PROXY",
        "tab_log":        "LOG",
        "tab_schedule":   "SCHEDULE",
        # Dashboard controls
        "category":       "Category :",
        "mode_lbl":       "Mode :",
        "start_sel":      "▶  START (SEL)",
        "stop_sel":       "■  STOP  (SEL)",
        "start_all":      "▶▶ START ALL",
        "stop_all":       "■■ STOP  ALL",
        "sel_all":        "☑ SELECT ALL",
        "desel":          "☐ DESELECT",
        # Stats
        "stat_devices":   "Devices :",
        "stat_running":   "Running :",
        "stat_selected":  "Selected :",
        "stat_heroes":    "Heroes :",
        "stat_gears":     "Gears :",
        # Table headers
        "col_check":      "✓",
        "col_no":         "#",
        "col_serial":     "Serial",
        "col_status":     "Status",
        "col_mode":       "Mode",
        "col_stage":      "Step / Stage",
        "col_action":     "Current action",
        # Status text
        "status_run":     "● RUNNING",
        "status_stop":    "○ STOPPED",
        # Status bar counters
        "sb_run":         "running",
        "sb_stop":        "stopped",
        "sb_no_device":   "No device found",
        "sb_cards":       "⊞ Cards",
        "sb_list":        "☰ List",
        # Warnings
        "no_sel_warn":    "Please select a device first",
        "no_sel_title":   "No Selection",
        # Editor
        "save_btn":       "SAVE",
        "reload_btn":     "RELOAD",
        "refresh_btn":    "REFRESH",
        "saved_ok":       "Saved successfully",
        "no_log":         "(No log yet)\n",
        # Loading states
        "loading":        "Processing...",
        # Preset
        "preset_lbl":     "Preset :",
        "preset_load":    "📥 Load",
        "preset_save":    "💾 Save As",
        "preset_del":     "🗑 Del",
        # Schedule
        "sched_start_lbl": "▶  Auto-Start Bot",
        "sched_stop_lbl":  "■  Auto-Stop Bot",
        "sched_enable":    "Enable",
        "sched_time_lbl":  "Scheduled Time",
        "sched_mode_lbl":  "Bot Mode",
        "sched_save":      "💾 Save Schedule",
        "sched_no_active": "No active schedule",
        "stats_reset":     "↺ Reset",
    },
}

def _uptime_str(seconds: int) -> str:
    if seconds <= 0:
        return ""
    h, r = divmod(seconds, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"

# ── สี theme ──
BG       = "#001514"
BG2      = "#041e1c"
BG3      = "#082824"
BG4      = "#000c0b"
FG       = "#fbfffe"
FG_DIM   = "#7a9490"
GREEN    = "#e6af2e"
GREEN_B  = "#f0c450"
RED      = "#c44020"
YELLOW   = "#e6af2e"
CYAN     = "#e6af2e"
ORANGE   = "#a3320b"
PURPLE   = "#6b0504"
BORDER   = "#0e2822"
BORDER_B = "#e6af2e"
FONT_M   = ("Segoe UI", 9)
FONT_B   = ("Segoe UI Semibold", 9)
FONT_BIG = ("Segoe UI Semibold", 11)
FONT_HDR = ("Segoe UI Semibold", 13)

THEMES = {
    # --- Original Themes ---
    "Garnet": {
        "BG": "#001514", "BG2": "#041e1c", "BG3": "#082824", "BG4": "#000c0b",
        "FG": "#fbfffe", "FG_DIM": "#7a9490", "GREEN": "#e6af2e", "GREEN_B": "#f0c450",
        "RED": "#c44020", "YELLOW": "#e6af2e", "CYAN": "#e6af2e", "ORANGE": "#a3320b",
        "PURPLE": "#6b0504", "BORDER": "#0e2822", "BORDER_B": "#e6af2e",
    },
    "Navy": {
        "BG": "#090f1a", "BG2": "#0d1e32", "BG3": "#13315c", "BG4": "#060c14",
        "FG": "#eef4ed", "FG_DIM": "#8da9c4", "GREEN": "#4ecba8", "GREEN_B": "#6ddabb",
        "RED": "#f06878", "YELLOW": "#f0b85a", "CYAN": "#8da9c4", "ORANGE": "#e8924e",
        "PURPLE": "#6a95c0", "BORDER": "#134074", "BORDER_B": "#8da9c4",
    },
    "Violet": {
        "BG": "#0d0818", "BG2": "#140c24", "BG3": "#1c1032", "BG4": "#080510",
        "FG": "#fff3f0", "FG_DIM": "#8868a8", "GREEN": "#4ecba8", "GREEN_B": "#6ddabb",
        "RED": "#f487b6", "YELLOW": "#fde12d", "CYAN": "#9046cf", "ORANGE": "#cc59d2",
        "PURPLE": "#cc59d2", "BORDER": "#2a1448", "BORDER_B": "#9046cf",
    },
    "Teal": {
        "BG": "#060f0d", "BG2": "#0c1916", "BG3": "#112218", "BG4": "#040a08",
        "FG": "#cce8e2", "FG_DIM": "#7e998a", "GREEN": "#2de1c2", "GREEN_B": "#6ad5cb",
        "RED": "#f06878", "YELLOW": "#f0b85a", "CYAN": "#2de1c2", "ORANGE": "#e8924e",
        "PURPLE": "#7fbeab", "BORDER": "#163828", "BORDER_B": "#6ad5cb",
    },
    "Forest": {
        "BG": "#07100a", "BG2": "#0e1a10", "BG3": "#142018", "BG4": "#050a06",
        "FG": "#f2f5de", "FG_DIM": "#6a8a70", "GREEN": "#86e7b8", "GREEN_B": "#93ff96",
        "RED": "#f06878", "YELLOW": "#d0ffb7", "CYAN": "#86e7b8", "ORANGE": "#b2ffa8",
        "PURPLE": "#93ff96", "BORDER": "#1a2e1e", "BORDER_B": "#86e7b8",
    },

    # --- New Added Themes ---
    
    # 1. Dracula (Dark & Vibrant, Purple/Pink/Cyan accents)
    "Dracula": {
        "BG": "#282a36", "BG2": "#44475a", "BG3": "#6272a4", "BG4": "#1e1f29",
        "FG": "#f8f8f2", "FG_DIM": "#8a96c3", "GREEN": "#50fa7b", "GREEN_B": "#69ff94",
        "RED": "#ff5555", "YELLOW": "#f1fa8c", "CYAN": "#8be9fd", "ORANGE": "#ffb86c",
        "PURPLE": "#bd93f9", "BORDER": "#44475a", "BORDER_B": "#bd93f9",
    },

    # 2. Nord (Arctic, Cool, Bluish-grey)
    "Nord": {
        "BG": "#2e3440", "BG2": "#3b4252", "BG3": "#434c5e", "BG4": "#242933",
        "FG": "#eceff4", "FG_DIM": "#d8dee9", "GREEN": "#a3be8c", "GREEN_B": "#b4cc9d",
        "RED": "#bf616a", "YELLOW": "#ebcb8b", "CYAN": "#88c0d0", "ORANGE": "#d08770",
        "PURPLE": "#b48ead", "BORDER": "#4c566a", "BORDER_B": "#88c0d0",
    },

    # 3. Gruvbox (Retro, Warm, Earthy tones)
    "Gruvbox": {
        "BG": "#282828", "BG2": "#3c3836", "BG3": "#504945", "BG4": "#1d2021",
        "FG": "#ebdbb2", "FG_DIM": "#a89984", "GREEN": "#b8bb26", "GREEN_B": "#d79921",
        "RED": "#cc241d", "YELLOW": "#fabd2f", "CYAN": "#8ec07c", "ORANGE": "#fe8019",
        "PURPLE": "#d3869b", "BORDER": "#665c54", "BORDER_B": "#b8bb26",
    },

    # 4. Cyberpunk (High contrast, Neon lights)
    "Cyberpunk": {
        "BG": "#0d0f18", "BG2": "#151822", "BG3": "#1e2233", "BG4": "#07080d",
        "FG": "#fdf6e3", "FG_DIM": "#7a819b", "GREEN": "#00ff9f", "GREEN_B": "#00ffff",
        "RED": "#ff003c", "YELLOW": "#fcee0a", "CYAN": "#00f0ff", "ORANGE": "#ff6600",
        "PURPLE": "#d122e3", "BORDER": "#262b42", "BORDER_B": "#00f0ff",
    },

    # 5. Sakura (Cherry Blossom, Dark warm purple & soft pink)
    "Sakura": {
        "BG": "#2d202a", "BG2": "#3f2f3d", "BG3": "#544051", "BG4": "#1e151c",
        "FG": "#ffe6f0", "FG_DIM": "#bd98b1", "GREEN": "#a8e6cf", "GREEN_B": "#c4f0df",
        "RED": "#ff8b94", "YELLOW": "#ffd3b6", "CYAN": "#99e1e5", "ORANGE": "#ffaaa5",
        "PURPLE": "#d4a5a5", "BORDER": "#6b5468", "BORDER_B": "#ff8b94",
    },

    # 6. Espresso (Coffee inspired, Deep brown and creamy text)
    "Espresso": {
        "BG": "#221a16", "BG2": "#352923", "BG3": "#493931", "BG4": "#17120f",
        "FG": "#e3d3c8", "FG_DIM": "#9c877a", "GREEN": "#859900", "GREEN_B": "#a3ba00",
        "RED": "#dc322f", "YELLOW": "#b58900", "CYAN": "#2aa198", "ORANGE": "#cb4b16",
        "PURPLE": "#d33682", "BORDER": "#57473d", "BORDER_B": "#d3a886",
    },

    # 7. Abyss (Deep Sea, Darkest Blue with Aqua accents)
    "Abyss": {
        "BG": "#000b18", "BG2": "#00152b", "BG3": "#002447", "BG4": "#00050c",
        "FG": "#e0f0ff", "FG_DIM": "#5c7c99", "GREEN": "#18e3c8", "GREEN_B": "#5ff5e2",
        "RED": "#e33454", "YELLOW": "#e3c818", "CYAN": "#00bfff", "ORANGE": "#ff7f50",
        "PURPLE": "#9370db", "BORDER": "#00376b", "BORDER_B": "#00bfff",
    },

    # 8. Sunset (Warm Twilight, Deep purples and bright orange/yellow)
    "Sunset": {
        "BG": "#1c0d16", "BG2": "#2d1624", "BG3": "#422135", "BG4": "#10070c",
        "FG": "#fdf0ed", "FG_DIM": "#b3829b", "GREEN": "#8fdb8c", "GREEN_B": "#b0f0ad",
        "RED": "#e64553", "YELLOW": "#f9e2af", "CYAN": "#8caaee", "ORANGE": "#fab387",
        "PURPLE": "#cba6f7", "BORDER": "#593149", "BORDER_B": "#fab387",
    },

    # 9. Monokai (Classic Editor Theme, High contrast)
    "Monokai": {
        "BG": "#272822", "BG2": "#3e3d32", "BG3": "#49483e", "BG4": "#1c1d19",
        "FG": "#f8f8f2", "FG_DIM": "#75715e", "GREEN": "#a6e22e", "GREEN_B": "#bdf048",
        "RED": "#f92672", "YELLOW": "#e6db74", "CYAN": "#66d9ef", "ORANGE": "#fd971f",
        "PURPLE": "#ae81ff", "BORDER": "#49483e", "BORDER_B": "#a6e22e",
    },

    # 10. Hacker (Matrix style, Pure black and bright greens)
    "Hacker": {
        "BG": "#050505", "BG2": "#111111", "BG3": "#222222", "BG4": "#000000",
        "FG": "#00ff00", "FG_DIM": "#008800", "GREEN": "#00ff00", "GREEN_B": "#33ff33",
        "RED": "#ff0000", "YELLOW": "#ffff00", "CYAN": "#00ffff", "ORANGE": "#ff8800",
        "PURPLE": "#ff00ff", "BORDER": "#333333", "BORDER_B": "#00ff00",
    },

    # 11. Matcha (Zen, Soft muted greens and earthy text)
    "Matcha": {
        "BG": "#1d201a", "BG2": "#2b2f27", "BG3": "#3b4036", "BG4": "#141612",
        "FG": "#e2e2d5", "FG_DIM": "#909983", "GREEN": "#a1b56c", "GREEN_B": "#b8cc81",
        "RED": "#ab4642", "YELLOW": "#f7ca88", "CYAN": "#86c1b9", "ORANGE": "#dc9656",
        "PURPLE": "#ba8baf", "BORDER": "#4c5246", "BORDER_B": "#a1b56c",
    },

    # 12. Amethyst (Rich Dark Purples with bright colorful accents)
    "Amethyst": {
        "BG": "#110b1a", "BG2": "#1d142a", "BG3": "#2e2142", "BG4": "#0a060f",
        "FG": "#e9e1f5", "FG_DIM": "#8b7a9e", "GREEN": "#78e098", "GREEN_B": "#9cf0b5",
        "RED": "#e05e7a", "YELLOW": "#e6c16c", "CYAN": "#75d4e0", "ORANGE": "#e08b5e",
        "PURPLE": "#b675e0", "BORDER": "#42315c", "BORDER_B": "#b675e0",
    },

    # 13. Solarized Dark (Classic developer favorite, low contrast deep teal)
    "Solarized Dark": {
        "BG": "#002b36", "BG2": "#073642", "BG3": "#586e75", "BG4": "#001e26",
        "FG": "#839496", "FG_DIM": "#657b83", "GREEN": "#859900", "GREEN_B": "#859900",
        "RED": "#dc322f", "YELLOW": "#b58900", "CYAN": "#2aa198", "ORANGE": "#cb4b16",
        "PURPLE": "#6c71c4", "BORDER": "#073642", "BORDER_B": "#2aa198",
    },
    
    # 14. Midnight Gold (Deep dark blue with luxurious gold accents)
    "Midnight Gold": {
        "BG": "#0a0c10", "BG2": "#131722", "BG3": "#1e2436", "BG4": "#050608",
        "FG": "#f0f2f5", "FG_DIM": "#7d8590", "GREEN": "#3fb950", "GREEN_B": "#56d364",
        "RED": "#f85149", "YELLOW": "#d29922", "CYAN": "#2f81f7", "ORANGE": "#db6d28",
        "PURPLE": "#bf87fc", "BORDER": "#30363d", "BORDER_B": "#d29922",
    }
}
