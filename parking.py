import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
from datetime import datetime, date
import csv
import warnings

import cv2
import easyocr
import mysql.connector
from PIL import Image, ImageTk
from ultralytics import YOLO

warnings.filterwarnings("ignore", category=UserWarning)

# =========================================================
# SMART PARKING TUNISIA - CONFIGURATION
# =========================================================

DB_CONFIG = {
    "host": "localhost",
    "user": "root",
    "password": "",
    "database": "parking"
}

CAMERA_INDEX = 0
MODEL_PATH = "yolov8n.pt"

NAVY = "#192941"
DARK = "#18263D"
BG = "#F3F6FB"
WHITE = "#FFFFFF"
BLUE = "#243E62"
GREEN = "#21A477"
TEAL = "#13A99E"
ORANGE = "#F2A334"
RED = "#E65358"
TEXT = "#172B4D"
MUTED = "#8291A8"
BORDER = "#E1E7F0"

# =========================================================
# MAIN WINDOW
# =========================================================

root = tk.Tk()
root.title("Smart Parking Tunisia")
root.geometry("1250x800")
root.minsize(1050, 700)
root.configure(bg=BG)

# =========================================================
# DATABASE
# =========================================================

try:
    db = mysql.connector.connect(**DB_CONFIG)
    cur = db.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS pointage (
            id INT AUTO_INCREMENT PRIMARY KEY,
            plaque VARCHAR(30) NOT NULL,
            entree DATETIME NOT NULL,
            sortie DATETIME NULL,
            duree VARCHAR(30) NULL
        )
    """)
    db.commit()

except mysql.connector.Error as error:
    messagebox.showerror(
        "Database connection error",
        "Cannot connect to MySQL.\n\n"
        "Check that XAMPP MySQL is running and that the "
        "'parking' database exists.\n\n" + str(error)
    )
    root.destroy()
    raise SystemExit

# =========================================================
# AI MODELS
# =========================================================

try:
    model = YOLO(MODEL_PATH)
    ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
except Exception as error:
    messagebox.showerror("AI model error", str(error))
    db.close()
    root.destroy()
    raise SystemExit

# =========================================================
# APPLICATION VARIABLES
# =========================================================

cap = None
camera_job = None
camera_running = False
camera_paused = False
current_frame = None
captured_frame = None
current_mode = "NONE"
camera_index = CAMERA_INDEX

page_container = None
page_title = None
occupied_value = None
total_value = None
available_value = None
today_value = None

preview_label = None
captured_label = None
detection_label = None
plate_entry = None
history_table = None
vehicle_table = None
history_search = None
vehicle_search = None
report_text = None
camera_index_var = None

# =========================================================
# GENERAL UI HELPERS
# =========================================================

def make_card(parent, padding=14):
    return tk.Frame(
        parent,
        bg=WHITE,
        padx=padding,
        pady=padding,
        highlightbackground=BORDER,
        highlightthickness=1
    )


def make_button(parent, text, color, command, width=14):
    return tk.Button(
        parent,
        text=text,
        command=command,
        bg=color,
        fg=WHITE,
        activebackground=color,
        activeforeground=WHITE,
        font=("Segoe UI", 9, "bold"),
        relief="flat",
        bd=0,
        cursor="hand2",
        width=width,
        pady=9
    )


def make_label(parent, text, size=10, color=TEXT, bold=False, bg=WHITE):
    return tk.Label(
        parent,
        text=text,
        font=("Segoe UI", size, "bold" if bold else "normal"),
        fg=color,
        bg=bg
    )


def clear_page():
    for widget in page_container.winfo_children():
        widget.destroy()


def set_page_title(title):
    page_title.config(text=title)


def safe_db_refresh():
    try:
        if db.is_connected():
            db.ping(reconnect=True, attempts=2, delay=1)
            return True
    except mysql.connector.Error as error:
        messagebox.showerror("Database error", str(error))
    return False


# =========================================================
# DATABASE FUNCTIONS
# =========================================================

def get_statistics():
    cur.execute("SELECT COUNT(*) FROM pointage WHERE sortie IS NULL")
    occupied = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM pointage")
    total = cur.fetchone()[0]

    cur.execute(
        "SELECT COUNT(*) FROM pointage WHERE DATE(entree) = CURDATE()"
    )
    today_entries = cur.fetchone()[0]

    cur.execute(
        "SELECT COUNT(*) FROM pointage WHERE DATE(sortie) = CURDATE()"
    )
    today_exits = cur.fetchone()[0]

    return occupied, total, today_entries, today_exits


def get_history(search=""):
    if search:
        cur.execute("""
            SELECT id, plaque, entree, sortie, duree
            FROM pointage
            WHERE plaque LIKE %s
            ORDER BY id DESC
        """, ("%" + search + "%",))
    else:
        cur.execute("""
            SELECT id, plaque, entree, sortie, duree
            FROM pointage
            ORDER BY id DESC
        """)
    return cur.fetchall()


def refresh_all():
    if not safe_db_refresh():
        return
    if page_title.cget("text") == "Dashboard":
        show_dashboard()
    elif page_title.cget("text") == "Vehicle Management":
        show_vehicles()
    elif page_title.cget("text") == "Parking History":
        show_history()


def register_entry(plate=None):
    if plate is None:
        plate = plate_entry.get().strip().upper() if plate_entry else ""

    plate = plate.strip().upper()
    if not plate:
        messagebox.showwarning("Vehicle entry", "Enter a license plate.")
        return

    try:
        cur.execute("""
            SELECT id FROM pointage
            WHERE plaque = %s AND sortie IS NULL
            LIMIT 1
        """, (plate,))

        if cur.fetchone():
            messagebox.showwarning(
                "Vehicle entry",
                "This vehicle is already inside the parking."
            )
            return

        cur.execute("""
            INSERT INTO pointage (plaque, entree)
            VALUES (%s, %s)
        """, (plate, datetime.now()))

        db.commit()
        messagebox.showinfo(
            "Success",
            "Entry registered for " + plate
        )
        after_database_change()

    except mysql.connector.Error as error:
        db.rollback()
        messagebox.showerror("Database error", str(error))


def register_exit(plate=None):
    if plate is None:
        plate = plate_entry.get().strip().upper() if plate_entry else ""

    plate = plate.strip().upper()
    if not plate:
        messagebox.showwarning("Vehicle exit", "Enter a license plate.")
        return

    try:
        cur.execute("""
            SELECT id, entree
            FROM pointage
            WHERE plaque = %s AND sortie IS NULL
            ORDER BY id DESC
            LIMIT 1
        """, (plate,))

        record = cur.fetchone()

        if not record:
            messagebox.showwarning(
                "Vehicle exit",
                "No active parking entry was found for this vehicle."
            )
            return

        now = datetime.now()
        duration = str(now - record[1]).split(".")[0]

        cur.execute("""
            UPDATE pointage
            SET sortie = %s, duree = %s
            WHERE id = %s
        """, (now, duration, record[0]))

        db.commit()
        messagebox.showinfo(
            "Success",
            "Exit registered for " + plate + "\nDuration: " + duration
        )
        after_database_change()

    except mysql.connector.Error as error:
        db.rollback()
        messagebox.showerror("Database error", str(error))


def after_database_change():
    if page_title.cget("text") == "Dashboard":
        show_dashboard()
    elif page_title.cget("text") == "Vehicle Management":
        show_vehicles()
    elif page_title.cget("text") == "Parking History":
        show_history()
    elif page_title.cget("text") == "Reports & Statistics":
        show_reports()


# =========================================================
# VEHICLE DETECTION AND PLATE RECOGNITION
# =========================================================

def detect_vehicle(image):
    result = model(image, verbose=False)[0]
    found = []

    # COCO class IDs: car=2, bus=5, truck=7
    for box in result.boxes:
        if int(box.cls[0]) in (2, 5, 7):
            x1, y1, x2, y2 = map(int, box.xyxy[0])
            found.append((x1, y1, x2, y2))

    return max(
        found,
        key=lambda box: (box[2] - box[0]) * (box[3] - box[1]),
        default=None
    )


def find_plate(zone):
    if zone is None or zone.size == 0:
        return None

    gray = cv2.cvtColor(zone, cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 11, 17, 17)
    edges = cv2.Canny(gray, 30, 200)

    contours, _ = cv2.findContours(
        edges, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
    )

    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:20]:
        x, y, w, h = cv2.boundingRect(contour)
        if h > 0 and 2 < w / h < 6 and w > 60:
            return x, y, w, h

    return None


def read_plate(image):
    if image is None or image.size == 0:
        return ""

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=3, fy=3)
    gray = cv2.equalizeHist(gray)

    results = ocr.readtext(gray, allowlist="0123456789")
    results.sort(key=lambda item: item[0][0][0])

    numbers = [
        item[1].strip()
        for item in results
        if item[1].strip().isdigit()
    ]

    if len(numbers) >= 2:
        return numbers[0] + " TUN " + numbers[-1]
    return numbers[0] if numbers else ""


def analyse_image(image):
    result = image.copy()
    vehicle = detect_vehicle(image)
    plate_text = ""

    if vehicle:
        x1, y1, x2, y2 = vehicle
        cv2.rectangle(
            result, (x1, y1), (x2, y2), (40, 220, 130), 3
        )

        zone = image[y1:y2, x1:x2]
        plate = find_plate(zone)

        if plate:
            x, y, w, h = plate
            px, py = x + x1, y + y1
            cv2.rectangle(
                result, (px, py), (px + w, py + h), (255, 120, 30), 3
            )
            plate_text = read_plate(image[py:py+h, px:px+w])

        if plate_text:
            set_detection("Vehicle detected\nPlate: " + plate_text, GREEN)
        else:
            set_detection(
                "Vehicle detected\nPlate not readable.", ORANGE
            )
    else:
        set_detection("No vehicle detected.", RED)

    return result, plate_text


def set_detection(text, color=MUTED):
    if detection_label and detection_label.winfo_exists():
        detection_label.config(text=text, fg=color)


# =========================================================
# IMAGE DISPLAY
# =========================================================

def display_image(image, label, size):
    if image is None or label is None or not label.winfo_exists():
        return

    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    rgb = cv2.resize(rgb, size)
    photo = ImageTk.PhotoImage(Image.fromarray(rgb))
    label.config(image=photo, text="")
    label.image = photo


# =========================================================
# CAMERA FUNCTIONS
# =========================================================

def open_camera():
    global cap, camera_running, camera_paused, current_mode

    stop_camera()

    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        cap.release()
        cap = None
        messagebox.showerror(
            "Camera error",
            "Camera not found. Check the camera index in Settings."
        )
        return

    camera_running = True
    camera_paused = False
    current_mode = "REAL CAMERA"
    update_mode_label()
    camera_status_label.config(text="● Camera connected", fg=GREEN)
    set_detection("Camera connected. Waiting for a vehicle...")
    read_camera()


def read_camera():
    global current_frame, camera_job

    if not camera_running or camera_paused or cap is None:
        return

    success, image = cap.read()
    if success:
        current_frame = image.copy()
        display_image(image, preview_label, (620, 460))

    camera_job = root.after(30, read_camera)


def pause_camera():
    global camera_paused

    if cap is None:
        messagebox.showwarning("Camera", "Open the camera first.")
        return

    camera_paused = not camera_paused
    if camera_paused:
        pause_button.config(text="Resume")
    else:
        pause_button.config(text="Play / Pause")
        read_camera()


def stop_camera():
    global cap, camera_running, camera_paused, camera_job

    camera_running = False
    camera_paused = False

    if camera_job is not None:
        try:
            root.after_cancel(camera_job)
        except tk.TclError:
            pass
        camera_job = None

    if cap is not None:
        cap.release()
        cap = None

    if "pause_button" in globals() and pause_button.winfo_exists():
        pause_button.config(text="Play / Pause")


def capture_image():
    global captured_frame

    if current_frame is None:
        messagebox.showwarning("Capture", "There is no camera image to capture.")
        return

    captured_frame = current_frame.copy()
    display_image(captured_frame, captured_label, (270, 160))

    result, plate = analyse_image(captured_frame)
    display_image(result, preview_label, (620, 460))

    if plate and plate_entry:
        plate_entry.delete(0, tk.END)
        plate_entry.insert(0, plate)


def load_image_test():
    global current_frame, captured_frame, current_mode

    path = filedialog.askopenfilename(
        title="Select a vehicle image",
        filetypes=[("Image files", "*.jpg *.jpeg *.png *.bmp")]
    )
    if not path:
        return

    image = cv2.imread(path)
    if image is None:
        messagebox.showerror("Image", "Unable to open this image.")
        return

    stop_camera()
    current_frame = image.copy()
    captured_frame = image.copy()
    current_mode = "IMAGE TEST"
    update_mode_label()

    camera_status_label.config(text="● Image loaded", fg=GREEN)
    result, plate = analyse_image(image)

    display_image(result, preview_label, (620, 460))
    display_image(image, captured_label, (270, 160))

    if plate and plate_entry:
        plate_entry.delete(0, tk.END)
        plate_entry.insert(0, plate)


def update_mode_label():
    if mode_label and mode_label.winfo_exists():
        mode_label.config(text="MODE: " + current_mode)


# =========================================================
# SIMULATION
# =========================================================

def simulate_entry():
    stop_camera()
    global current_mode
    current_mode = "ENTRY SIMULATION"
    update_mode_label()

    if preview_label:
        preview_label.config(
            image="",
            text="ENTRY SIMULATION\n\nEnter a vehicle plate to simulate entry.",
            bg=DARK,
            fg=WHITE
        )
        preview_label.image = None

    plate = simpledialog.askstring(
        "Entry simulation", "Enter vehicle plate:"
    )
    if plate:
        register_entry(plate)


def simulate_exit():
    stop_camera()
    global current_mode
    current_mode = "EXIT SIMULATION"
    update_mode_label()

    if preview_label:
        preview_label.config(
            image="",
            text="EXIT SIMULATION\n\nEnter a vehicle plate to simulate exit.",
            bg=DARK,
            fg=WHITE
        )
        preview_label.image = None

    plate = simpledialog.askstring(
        "Exit simulation", "Enter vehicle plate:"
    )
    if plate:
        register_exit(plate)


# =========================================================
# DASHBOARD PAGE
# =========================================================

def create_stat_card(parent, title, value, color):
    box = make_card(parent, 15)
    box.pack(side="left", fill="x", expand=True, padx=5)
    make_label(box, title, 9, MUTED, True).pack(anchor="w")
    number = make_label(box, str(value), 24, color, True)
    number.pack(anchor="w", pady=(5, 0))
    return number


def show_dashboard():
    global occupied_value, total_value, available_value, today_value

    clear_page()
    set_page_title("Dashboard")

    try:
        occupied, total, today_entries, today_exits = get_statistics()
    except mysql.connector.Error as error:
        messagebox.showerror("Database error", str(error))
        return

    stats = tk.Frame(page_container, bg=BG)
    stats.pack(fill="x", pady=(0, 14))

    occupied_value = create_stat_card(
        stats, "VEHICLES INSIDE", occupied, GREEN
    )
    total_value = create_stat_card(
        stats, "TOTAL RECORDS", total, TEAL
    )
    available_value = create_stat_card(
        stats, "COMPLETED SESSIONS", total - occupied, BLUE
    )
    today_value = create_stat_card(
        stats, "TODAY'S ENTRIES", today_entries, ORANGE
    )

    activity = make_card(page_container)
    activity.pack(fill="both", expand=True, pady=5)

    top = tk.Frame(activity, bg=WHITE)
    top.pack(fill="x", pady=(0, 10))
    make_label(top, "Recent Parking Activity", 13, TEXT, True).pack(side="left")
    make_button(top, "Refresh", BLUE, show_dashboard, 10).pack(side="right")

    columns = ("Plate", "Entry time", "Exit time", "Duration")
    table = ttk.Treeview(
        activity, columns=columns, show="headings", height=12
    )
    for column in columns:
        table.heading(column, text=column)
        table.column(column, anchor="center", width=180)
    table.pack(fill="both", expand=True)

    for row in get_history()[:15]:
        table.insert("", "end", values=(
            row[1], row[2],
            row[3] if row[3] else "Inside parking",
            row[4] if row[4] else "-"
        ))

    footer = tk.Frame(page_container, bg=BG)
    footer.pack(fill="x", pady=8)
    make_label(
        footer,
        "Parking status: " + str(occupied) + " vehicle(s) currently inside",
        10, MUTED, False, BG
    ).pack(anchor="w")


# =========================================================
# LIVE MONITORING PAGE
# =========================================================

def show_live_monitoring():
    global preview_label, captured_label, detection_label
    global plate_entry, camera_status_label, pause_button

    clear_page()
    set_page_title("Live Monitoring")

    modes = tk.Frame(page_container, bg=BG)
    modes.pack(fill="x", pady=(0, 12))

    make_button(modes, "Real Camera", GREEN, open_camera, 14).pack(side="left", padx=(0, 6))
    make_button(modes, "Entry Simulation", TEAL, simulate_entry, 14).pack(side="left", padx=3)
    make_button(modes, "Exit Simulation", BLUE, simulate_exit, 14).pack(side="left", padx=3)
    make_button(modes, "Image Test", ORANGE, load_image_test, 14).pack(side="left", padx=3)

    body = tk.Frame(page_container, bg=BG)
    body.pack(fill="both", expand=True)

    left = make_card(body, 12)
    left.pack(side="left", fill="both", expand=True, padx=(0, 10))

    right = tk.Frame(body, bg=BG, width=285)
    right.pack(side="right", fill="y")
    right.pack_propagate(False)

    top = tk.Frame(left, bg=WHITE)
    top.pack(fill="x", pady=(0, 10))
    make_label(top, "Preview", 12, TEXT, True).pack(side="left")
    camera_status_label = make_label(
        top, "Idle", 9, MUTED, False
    )
    camera_status_label.pack(side="right")

    preview_label = tk.Label(
        left,
        text="No source selected.\nPick a mode above.",
        bg=DARK,
        fg="#C7D5E8",
        font=("Segoe UI", 11)
    )
    preview_label.pack(fill="both", expand=True)

    controls = tk.Frame(left, bg=WHITE)
    controls.pack(fill="x", pady=(10, 0))

    pause_button = make_button(
        controls, "Play / Pause", TEAL, pause_camera, 12
    )
    pause_button.pack(side="left", padx=3)

    make_button(controls, "Stop", RED, stop_camera, 10).pack(side="left", padx=3)
    make_button(controls, "Capture", ORANGE, capture_image, 10).pack(side="left", padx=3)
    make_button(controls, "Load File...", BLUE, load_image_test, 12).pack(side="left", padx=3)

    captured_card = make_card(right, 12)
    captured_card.pack(fill="x", pady=(0, 10))
    make_label(captured_card, "Captured frame", 12, TEXT, True).pack(anchor="w", pady=(0, 10))

    captured_label = tk.Label(
        captured_card,
        text="No frame captured yet.",
        bg=BG,
        fg=MUTED,
        width=30,
        height=9
    )
    captured_label.pack(fill="x")

    status_card = make_card(right, 12)
    status_card.pack(fill="both", expand=True)
    make_label(status_card, "Detection status", 12, TEXT, True).pack(anchor="w", pady=(0, 10))

    detection_label = tk.Label(
        status_card,
        text="Waiting for stream...",
        bg=WHITE,
        fg=MUTED,
        justify="left",
        anchor="nw",
        font=("Segoe UI", 10)
    )
    detection_label.pack(fill="both", expand=True)

    plate_card = make_card(page_container, 10)
    plate_card.pack(fill="x", pady=(10, 0))

    make_label(plate_card, "Vehicle plate:", 10, TEXT, True).pack(side="left", padx=(0, 8))

    plate_entry = tk.Entry(
        plate_card,
        font=("Segoe UI", 11),
        width=20,
        relief="solid",
        bd=1
    )
    plate_entry.pack(side="left", ipady=5, padx=4)

    make_button(
        plate_card, "Register Entry", GREEN, register_entry, 14
    ).pack(side="left", padx=5)

    make_button(
        plate_card, "Register Exit", RED, register_exit, 14
    ).pack(side="left", padx=5)


# =========================================================
# VEHICLE MANAGEMENT PAGE
# =========================================================

def show_vehicles():
    global vehicle_table, vehicle_search

    clear_page()
    set_page_title("Vehicle Management")

    top = make_card(page_container)
    top.pack(fill="x", pady=(0, 12))

    make_label(top, "Manage registered vehicles", 13, TEXT, True).pack(anchor="w")

    actions = tk.Frame(top, bg=WHITE)
    actions.pack(fill="x", pady=(10, 0))

    make_label(actions, "Search plate:", 10, MUTED).pack(side="left")
    vehicle_search = tk.Entry(actions, font=("Segoe UI", 10), width=25)
    vehicle_search.pack(side="left", padx=8, ipady=5)

    table_card = make_card(page_container)
    table_card.pack(fill="both", expand=True)

    columns = ("Plate", "Status", "Last entry", "Last exit")
    vehicle_table = ttk.Treeview(
        table_card, columns=columns, show="headings", height=15
    )
    for column in columns:
        vehicle_table.heading(column, text=column)
        vehicle_table.column(column, anchor="center", width=190)
    vehicle_table.pack(fill="both", expand=True)

    def refresh():
        for item in vehicle_table.get_children():
            vehicle_table.delete(item)

        search = vehicle_search.get().strip().upper()
        sql = """
            SELECT p.plaque,
                   CASE WHEN p.sortie IS NULL THEN 'Inside' ELSE 'Outside' END,
                   p.entree, p.sortie
            FROM pointage p
            INNER JOIN (
                SELECT plaque, MAX(id) AS last_id
                FROM pointage
                GROUP BY plaque
            ) latest ON p.id = latest.last_id
        """
        params = ()
        if search:
            sql += " WHERE p.plaque LIKE %s"
            params = ("%" + search + "%",)
        sql += " ORDER BY p.id DESC"

        cur.execute(sql, params)
        for row in cur.fetchall():
            vehicle_table.insert("", "end", values=(
                row[0], row[1], row[2],
                row[3] if row[3] else "-"
            ))

    def selected_plate():
        selected = vehicle_table.selection()
        if not selected:
            messagebox.showwarning("Vehicle", "Select a vehicle first.")
            return None
        return vehicle_table.item(selected[0], "values")[0]

    def mark_entry():
        plate = selected_plate()
        if plate:
            register_entry(plate)

    def mark_exit():
        plate = selected_plate()
        if plate:
            register_exit(plate)

    make_button(actions, "Search", BLUE, refresh, 10).pack(side="left", padx=4)
    make_button(actions, "Refresh", TEAL, refresh, 10).pack(side="left", padx=4)
    make_button(actions, "New Entry", GREEN, mark_entry, 11).pack(side="left", padx=4)
    make_button(actions, "Register Exit", RED, mark_exit, 12).pack(side="left", padx=4)

    refresh()


# =========================================================
# PARKING HISTORY PAGE
# =========================================================

def show_history():
    global history_table, history_search

    clear_page()
    set_page_title("Parking History")

    top = make_card(page_container)
    top.pack(fill="x", pady=(0, 12))

    make_label(top, "Search and review all parking records", 13, TEXT, True).pack(anchor="w")

    tools = tk.Frame(top, bg=WHITE)
    tools.pack(fill="x", pady=(10, 0))

    make_label(tools, "License plate:", 10, MUTED).pack(side="left")
    history_search = tk.Entry(tools, font=("Segoe UI", 10), width=25)
    history_search.pack(side="left", padx=8, ipady=5)

    table_card = make_card(page_container)
    table_card.pack(fill="both", expand=True)

    columns = ("ID", "Plate", "Entry time", "Exit time", "Duration")
    history_table = ttk.Treeview(
        table_card, columns=columns, show="headings", height=16
    )

    widths = (55, 150, 210, 210, 130)
    for column, width in zip(columns, widths):
        history_table.heading(column, text=column)
        history_table.column(column, anchor="center", width=width)

    history_table.pack(fill="both", expand=True)

    def refresh():
        for item in history_table.get_children():
            history_table.delete(item)

        rows = get_history(history_search.get().strip().upper())
        for row in rows:
            history_table.insert("", "end", values=(
                row[0], row[1], row[2],
                row[3] if row[3] else "Inside parking",
                row[4] if row[4] else "-"
            ))

    def export_csv():
        rows = get_history(history_search.get().strip().upper())
        if not rows:
            messagebox.showinfo("Export", "There are no records to export.")
            return

        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV files", "*.csv")],
            initialfile="parking_history.csv"
        )
        if not path:
            return

        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as file:
                writer = csv.writer(file)
                writer.writerow(["ID", "Plate", "Entry", "Exit", "Duration"])
                writer.writerows(rows)
            messagebox.showinfo("Export", "History exported successfully.")
        except OSError as error:
            messagebox.showerror("Export error", str(error))

    make_button(tools, "Search", BLUE, refresh, 10).pack(side="left", padx=4)
    make_button(tools, "Refresh", TEAL, refresh, 10).pack(side="left", padx=4)
    make_button(tools, "Export CSV", GREEN, export_csv, 12).pack(side="left", padx=4)

    refresh()


# =========================================================
# REPORTS AND STATISTICS PAGE
# =========================================================

def show_reports():
    global report_text

    clear_page()
    set_page_title("Reports & Statistics")

    try:
        occupied, total, today_entries, today_exits = get_statistics()
        cur.execute("""
            SELECT entree, sortie
            FROM pointage
            WHERE sortie IS NOT NULL
        """)
        completed = cur.fetchall()
    except mysql.connector.Error as error:
        messagebox.showerror("Reports", str(error))
        return

    durations = []
    for entry_time, exit_time in completed:
        if entry_time and exit_time:
            durations.append((exit_time - entry_time).total_seconds())

    average = "-"
    if durations:
        seconds = int(sum(durations) / len(durations))
        average = str(seconds // 3600) + "h " + str((seconds % 3600) // 60) + "min"

    report = make_card(page_container, 20)
    report.pack(fill="both", expand=True)

    make_label(report, "Parking Activity Report", 17, TEXT, True).pack(anchor="w", pady=(0, 15))

    report_text = tk.Text(
        report,
        font=("Segoe UI", 11),
        bg="#F7F9FC",
        fg=TEXT,
        relief="flat",
        height=18,
        padx=15,
        pady=15
    )
    report_text.pack(fill="both", expand=True)

    content = (
        "SMART PARKING TUNISIA - REPORT\n"
        "Generated on: " + datetime.now().strftime("%d/%m/%Y %H:%M") + "\n\n"
        "---------------------------------------------\n"
        "PARKING OVERVIEW\n"
        "---------------------------------------------\n"
        "Total parking records: " + str(total) + "\n"
        "Vehicles currently inside: " + str(occupied) + "\n"
        "Completed parking sessions: " + str(total - occupied) + "\n\n"
        "---------------------------------------------\n"
        "TODAY'S ACTIVITY\n"
        "---------------------------------------------\n"
        "Entries today: " + str(today_entries) + "\n"
        "Exits today: " + str(today_exits) + "\n\n"
        "---------------------------------------------\n"
        "DURATION STATISTICS\n"
        "---------------------------------------------\n"
        "Completed sessions: " + str(len(durations)) + "\n"
        "Average parking duration: " + average + "\n\n"
        "Note: Financial revenue is not calculated because no tariff "
        "or payment field is currently stored in the database.\n"
    )

    report_text.insert("1.0", content)
    report_text.config(state="disabled")

    def save_report():
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            filetypes=[("Text files", "*.txt")],
            initialfile="parking_report.txt"
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(content)
            messagebox.showinfo("Report", "Report saved successfully.")
        except OSError as error:
            messagebox.showerror("Report error", str(error))

    make_button(report, "Export Report", GREEN, save_report, 15).pack(anchor="e", pady=(12, 0))


# =========================================================
# SETTINGS PAGE
# =========================================================

def show_settings():
    global camera_index_var

    clear_page()
    set_page_title("Settings")

    settings = make_card(page_container, 22)
    settings.pack(fill="x", pady=(0, 12))

    make_label(settings, "Application Settings", 16, TEXT, True).pack(anchor="w", pady=(0, 15))

    make_label(settings, "Camera configuration", 11, TEXT, True).pack(anchor="w")

    row = tk.Frame(settings, bg=WHITE)
    row.pack(fill="x", pady=10)

    make_label(row, "Camera index:", 10, MUTED).pack(side="left")

    camera_index_var = tk.StringVar(value=str(camera_index))
    camera_input = tk.Entry(
        row, textvariable=camera_index_var,
        font=("Segoe UI", 10), width=8
    )
    camera_input.pack(side="left", padx=10, ipady=5)

    def save_camera_setting():
        global camera_index
        try:
            new_index = int(camera_index_var.get())
            if new_index < 0:
                raise ValueError
            camera_index = new_index
            messagebox.showinfo(
                "Settings",
                "Camera index saved. Reopen the camera to apply it."
            )
        except ValueError:
            messagebox.showerror(
                "Settings", "Camera index must be a positive integer."
            )

    make_button(
        settings, "Save Camera Setting", BLUE,
        save_camera_setting, 22
    ).pack(anchor="w", pady=5)

    database_card = make_card(page_container, 22)
    database_card.pack(fill="x", pady=10)

    make_label(database_card, "Database Information", 15, TEXT, True).pack(anchor="w", pady=(0, 10))

    for line in (
        "Database: parking",
        "Host: localhost",
        "User: root",
        "Table: pointage",
        "Connection: MySQL / XAMPP"
    ):
        make_label(database_card, line, 10, MUTED).pack(anchor="w", pady=3)

    make_button(
        database_card, "Test Database Connection", TEAL,
        test_database, 25
    ).pack(anchor="w", pady=12)


def test_database():
    try:
        db.ping(reconnect=True, attempts=2, delay=1)
        messagebox.showinfo("Database", "MySQL connection is working.")
    except mysql.connector.Error as error:
        messagebox.showerror("Database", str(error))


# =========================================================
# ABOUT PAGE
# =========================================================

def show_about():
    clear_page()
    set_page_title("About")

    about = make_card(page_container, 28)
    about.pack(fill="both", expand=True)

    make_label(
        about, "SMART PARKING TUNISIA",
        22, BLUE, True
    ).pack(anchor="center", pady=(35, 12))

    make_label(
        about,
        "Intelligent Parking Management System",
        12, TEAL, True
    ).pack(anchor="center", pady=5)

    description = (
        "Smart Parking Tunisia is a desktop application designed "
        "to simplify parking management.\n\n"
        "The application allows the user to monitor vehicles, "
        "recognize license plates, register vehicle entries and exits, "
        "and consult parking records.\n\n"
        "TECHNOLOGIES USED\n\n"
        "• Python - Main programming language\n"
        "• Tkinter - Desktop graphical interface\n"
        "• MySQL / HeidiSQL - Database management\n"
        "• OpenCV - Camera and image processing\n"
        "• YOLOv8 - Vehicle detection\n"
        "• EasyOCR - Text recognition\n\n"
        "PROJECT: SMART PARKING TUNISIA\n"
        "VERSION: 1.0"
    )

    make_label(
        about, description, 11, MUTED, False
    ).pack(anchor="center", pady=25)


# =========================================================
# NAVIGATION
# =========================================================

def navigate(page):
    stop_camera()
    pages = {
        "Dashboard": show_dashboard,
        "Live Monitoring": show_live_monitoring,
        "Vehicle Management": show_vehicles,
        "Parking History": show_history,
        "Reports & Statistics": show_reports,
        "Settings": show_settings,
        "About": show_about
    }
    pages[page]()


# =========================================================
# SIDEBAR
# =========================================================

sidebar = tk.Frame(root, bg=NAVY, width=165)
sidebar.pack(side="left", fill="y")
sidebar.pack_propagate(False)

tk.Label(
    sidebar,
    text="Smart Parking",
    font=("Segoe UI", 14, "bold"),
    bg=NAVY,
    fg=WHITE
).pack(anchor="w", padx=13, pady=(22, 4))

tk.Label(
    sidebar,
    text="Tunisia",
    font=("Segoe UI", 9),
    bg=NAVY,
    fg="#A9BAD0"
).pack(anchor="w", padx=13)

make_button(
    sidebar, "SIMULATION MODE", ORANGE,
    simulate_entry, 16
).pack(padx=8, pady=18)

nav_items = [
    ("Dashboard", show_dashboard),
    ("Live Monitoring", show_live_monitoring),
    ("Vehicle Management", show_vehicles),
    ("Parking History", show_history),
    ("Reports & Statistics", show_reports),
    ("Settings", show_settings),
    ("About", show_about)
]

for name, command in nav_items:
    tk.Button(
        sidebar,
        text=name,
        command=lambda n=name: navigate(n),
        bg=NAVY,
        fg=WHITE,
        activebackground=BLUE,
        activeforeground=WHITE,
        font=("Segoe UI", 9),
        relief="flat",
        anchor="w",
        padx=15,
        pady=12,
        cursor="hand2"
    ).pack(fill="x", padx=5, pady=2)

tk.Label(
    sidebar,
    text="● Smart Parking System",
    font=("Segoe UI", 8),
    bg=NAVY,
    fg=ORANGE
).pack(side="bottom", anchor="w", padx=10, pady=15)

# =========================================================
# MAIN CONTENT AREA
# =========================================================

content = tk.Frame(root, bg=BG)
content.pack(side="left", fill="both", expand=True)

header = tk.Frame(content, bg=BG)
header.pack(fill="x", padx=27, pady=(20, 12))

page_title = tk.Label(
    header,
    text="Dashboard",
    font=("Segoe UI", 20, "bold"),
    bg=BG,
    fg=TEXT
)
page_title.pack(side="left")

mode_label = tk.Label(
    header,
    text="MODE: NONE",
    font=("Segoe UI", 8, "bold"),
    bg="#718096",
    fg=WHITE,
    padx=12,
    pady=7
)
mode_label.pack(side="right")

page_container = tk.Frame(content, bg=BG)
page_container.pack(fill="both", expand=True, padx=27, pady=(0, 20))

# =========================================================
# TREEVIEW STYLE
# =========================================================

style = ttk.Style()
style.theme_use("clam")

style.configure(
    "Treeview",
    background=WHITE,
    foreground=TEXT,
    fieldbackground=WHITE,
    rowheight=32,
    font=("Segoe UI", 9),
    borderwidth=0
)

style.configure(
    "Treeview.Heading",
    background="#EAF0F8",
    foreground=TEXT,
    font=("Segoe UI", 9, "bold"),
    padding=8
)

style.map(
    "Treeview",
    background=[("selected", "#D8E9F7")],
    foreground=[("selected", TEXT)]
)

# =========================================================
# APPLICATION CLOSE
# =========================================================

def close_application():
    stop_camera()

    try:
        if cur:
            cur.close()
        if db.is_connected():
            db.close()
    except mysql.connector.Error:
        pass

    root.destroy()


root.protocol("WM_DELETE_WINDOW", close_application)

# Start on Dashboard
show_dashboard()
root.mainloop()
