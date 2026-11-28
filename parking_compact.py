import csv
import tkinter as tk
import warnings
from datetime import datetime
from tkinter import ttk, messagebox, filedialog, simpledialog

import cv2
import easyocr
import mysql.connector
from PIL import Image, ImageTk
from ultralytics import YOLO

warnings.filterwarnings("ignore", category=UserWarning)

DB_CONFIG = {"host": "localhost", "user": "root", "password": "", "database": "parking"}
CAMERA_INDEX = 0
MODEL_PATH = "yolov8n.pt"

NAVY, DARK, BG, WHITE = "#192941", "#18263D", "#F3F6FB", "#FFFFFF"
BLUE, GREEN, TEAL = "#243E62", "#21A477", "#13A99E"
ORANGE, RED, TEXT = "#F2A334", "#E65358", "#172B4D"
MUTED, BORDER = "#8291A8", "#E1E7F0"
FONT = "Segoe UI"

root = tk.Tk()
root.title("Smart Parking Tunisia")
root.geometry("1250x800")
root.minsize(1050, 700)
root.configure(bg=BG)


def fatal(title, message):
    messagebox.showerror(title, message)
    root.destroy()
    raise SystemExit


# ---------- base de données et modèles ----------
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
    fatal("Database connection error",
          "Cannot connect to MySQL.\n\nCheck that XAMPP MySQL is running and that the "
          "'parking' database exists.\n\n" + str(error))

try:
    model = YOLO(MODEL_PATH)
    ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
except Exception as error:
    db.close()
    fatal("AI model error", str(error))

cap = None
camera_job = None
camera_paused = False
current_frame = None
camera_index = CAMERA_INDEX

preview_label = captured_label = detection_label = None
plate_entry = camera_status_label = pause_button = None


# ---------- outils d'interface ----------
def make_card(parent, padding=14):
    return tk.Frame(parent, bg=WHITE, padx=padding, pady=padding,
                    highlightbackground=BORDER, highlightthickness=1)


def make_button(parent, text, color, command, width=14):
    return tk.Button(parent, text=text, command=command, bg=color, fg=WHITE,
                     activebackground=color, activeforeground=WHITE,
                     font=(FONT, 9, "bold"), relief="flat", bd=0,
                     cursor="hand2", width=width, pady=9)


def make_label(parent, text, size=10, color=TEXT, bold=False, bg=WHITE):
    return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                    fg=color, bg=bg)


def make_table(parent, columns, height, widths):
    table = ttk.Treeview(parent, columns=columns, show="headings", height=height)
    for column, width in zip(columns, widths):
        table.heading(column, text=column)
        table.column(column, anchor="center", width=width)
    table.pack(fill="both", expand=True)
    return table


def new_page(title):
    for widget in page_container.winfo_children():
        widget.destroy()
    page_title.config(text=title)


def set_mode(mode):
    mode_label.config(text="MODE: " + mode)


# ---------- base de données ----------
def query(sql, params=()):
    cur.execute(sql, params)
    return cur.fetchall()


def count(where=""):
    return query("SELECT COUNT(*) FROM pointage " + where)[0][0]


def get_statistics():
    return (count("WHERE sortie IS NULL"), count(),
            count("WHERE DATE(entree) = CURDATE()"), count("WHERE DATE(sortie) = CURDATE()"))


def get_history(search=""):
    return query("SELECT id, plaque, entree, sortie, duree FROM pointage "
                 "WHERE plaque LIKE %s ORDER BY id DESC", ("%" + search + "%",))


def fmt(row):
    return row[0], row[1], row[2], row[3] or "Inside parking", row[4] or "-"


def after_database_change():
    name = page_title.cget("text")
    if name in ("Dashboard", "Vehicle Management", "Parking History", "Reports & Statistics"):
        PAGES[name]()


def ask_plate(plate, title):
    if plate is None:
        plate = plate_entry.get() if plate_entry else ""
    plate = plate.strip().upper()
    if not plate:
        messagebox.showwarning(title, "Enter a license plate.")
    return plate


def register_entry(plate=None):
    plate = ask_plate(plate, "Vehicle entry")
    if not plate:
        return
    try:
        if query("SELECT id FROM pointage WHERE plaque = %s AND sortie IS NULL LIMIT 1", (plate,)):
            messagebox.showwarning("Vehicle entry", "This vehicle is already inside the parking.")
            return
        cur.execute("INSERT INTO pointage (plaque, entree) VALUES (%s, %s)", (plate, datetime.now()))
        db.commit()
        messagebox.showinfo("Success", "Entry registered for " + plate)
        after_database_change()
    except mysql.connector.Error as error:
        db.rollback()
        messagebox.showerror("Database error", str(error))


def register_exit(plate=None):
    plate = ask_plate(plate, "Vehicle exit")
    if not plate:
        return
    try:
        record = query("SELECT id, entree FROM pointage WHERE plaque = %s AND sortie IS NULL "
                       "ORDER BY id DESC LIMIT 1", (plate,))
        if not record:
            messagebox.showwarning("Vehicle exit", "No active parking entry was found for this vehicle.")
            return
        now = datetime.now()
        duration = str(now - record[0][1]).split(".")[0]
        cur.execute("UPDATE pointage SET sortie = %s, duree = %s WHERE id = %s",
                    (now, duration, record[0][0]))
        db.commit()
        messagebox.showinfo("Success", "Exit registered for " + plate + "\nDuration: " + duration)
        after_database_change()
    except mysql.connector.Error as error:
        db.rollback()
        messagebox.showerror("Database error", str(error))


# ---------- détection du véhicule et de la plaque ----------
def detect_vehicle(image):
    boxes = [tuple(map(int, box.xyxy[0])) for box in model(image, verbose=False)[0].boxes
             if int(box.cls[0]) in (2, 5, 7)]  # car, bus, truck
    return max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), default=None)


def find_plate(zone):
    if zone is None or zone.size == 0:
        return None
    gray = cv2.bilateralFilter(cv2.cvtColor(zone, cv2.COLOR_BGR2GRAY), 11, 17, 17)
    contours, _ = cv2.findContours(cv2.Canny(gray, 30, 200), cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:20]:
        x, y, w, h = cv2.boundingRect(contour)
        if h > 0 and 2 < w / h < 6 and w > 60:
            return x, y, w, h
    return None


def read_plate(image):
    if image is None or image.size == 0:
        return ""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(cv2.resize(gray, None, fx=3, fy=3))
    results = sorted(ocr.readtext(gray, allowlist="0123456789"), key=lambda r: r[0][0][0])
    numbers = [r[1].strip() for r in results if r[1].strip().isdigit()]
    if len(numbers) >= 2:
        return numbers[0] + " TUN " + numbers[-1]
    return numbers[0] if numbers else ""


def set_detection(text, color=MUTED):
    if detection_label and detection_label.winfo_exists():
        detection_label.config(text=text, fg=color)


def analyse_image(image):
    result = image.copy()
    vehicle = detect_vehicle(image)
    plate_text = ""
    if vehicle:
        x1, y1, x2, y2 = vehicle
        cv2.rectangle(result, (x1, y1), (x2, y2), (40, 220, 130), 3)
        plate = find_plate(image[y1:y2, x1:x2])
        if plate:
            px, py, w, h = plate[0] + x1, plate[1] + y1, plate[2], plate[3]
            cv2.rectangle(result, (px, py), (px + w, py + h), (255, 120, 30), 3)
            plate_text = read_plate(image[py:py + h, px:px + w])

    if not vehicle:
        set_detection("No vehicle detected.", RED)
    elif plate_text:
        set_detection("Vehicle detected\nPlate: " + plate_text, GREEN)
    else:
        set_detection("Vehicle detected\nPlate not readable.", ORANGE)
    return result, plate_text


def display_image(image, label, size):
    if image is None or label is None or not label.winfo_exists():
        return
    photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(cv2.resize(image, size), cv2.COLOR_BGR2RGB)))
    label.config(image=photo, text="")
    label.image = photo


def fill_plate(plate):
    if plate and plate_entry:
        plate_entry.delete(0, tk.END)
        plate_entry.insert(0, plate)


# ---------- caméra ----------
def open_camera():
    global cap
    stop_camera()
    cap = cv2.VideoCapture(camera_index)
    if not cap.isOpened():
        cap.release()
        cap = None
        messagebox.showerror("Camera error", "Camera not found. Check the camera index in Settings.")
        return
    set_mode("REAL CAMERA")
    camera_status_label.config(text="● Camera connected", fg=GREEN)
    set_detection("Camera connected. Waiting for a vehicle...")
    read_camera()


def read_camera():
    global current_frame, camera_job
    if cap is None or camera_paused:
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
    pause_button.config(text="Resume" if camera_paused else "Play / Pause")
    if not camera_paused:
        read_camera()


def stop_camera():
    global cap, camera_paused, camera_job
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
    if pause_button and pause_button.winfo_exists():
        pause_button.config(text="Play / Pause")


def capture_image():
    if current_frame is None:
        messagebox.showwarning("Capture", "There is no camera image to capture.")
        return
    frame = current_frame.copy()
    display_image(frame, captured_label, (270, 160))
    result, plate = analyse_image(frame)
    display_image(result, preview_label, (620, 460))
    fill_plate(plate)


def load_image_test():
    global current_frame
    path = filedialog.askopenfilename(title="Select a vehicle image",
                                      filetypes=[("Image files", "*.jpg *.jpeg *.png *.bmp")])
    if not path:
        return
    image = cv2.imread(path)
    if image is None:
        messagebox.showerror("Image", "Unable to open this image.")
        return
    stop_camera()
    current_frame = image.copy()
    set_mode("IMAGE TEST")
    camera_status_label.config(text="● Image loaded", fg=GREEN)
    result, plate = analyse_image(image)
    display_image(result, preview_label, (620, 460))
    display_image(image, captured_label, (270, 160))
    fill_plate(plate)


def simulate(kind):
    stop_camera()
    set_mode(kind.upper() + " SIMULATION")
    if preview_label and preview_label.winfo_exists():
        preview_label.config(image="", bg=DARK, fg=WHITE, text=kind.upper() + " SIMULATION\n\n"
                             "Enter a vehicle plate to simulate " + kind + ".")
        preview_label.image = None
    plate = simpledialog.askstring(kind.capitalize() + " simulation", "Enter vehicle plate:")
    if plate:
        (register_entry if kind == "entry" else register_exit)(plate)


# ---------- pages ----------
def create_stat_card(parent, title, value, color):
    box = make_card(parent, 15)
    box.pack(side="left", fill="x", expand=True, padx=5)
    make_label(box, title, 9, MUTED, True).pack(anchor="w")
    make_label(box, str(value), 24, color, True).pack(anchor="w", pady=(5, 0))


def show_dashboard():
    new_page("Dashboard")
    try:
        occupied, total, today_entries, _ = get_statistics()
    except mysql.connector.Error as error:
        messagebox.showerror("Database error", str(error))
        return

    stats = tk.Frame(page_container, bg=BG)
    stats.pack(fill="x", pady=(0, 14))
    for title, value, color in (("VEHICLES INSIDE", occupied, GREEN), ("TOTAL RECORDS", total, TEAL),
                                ("COMPLETED SESSIONS", total - occupied, BLUE),
                                ("TODAY'S ENTRIES", today_entries, ORANGE)):
        create_stat_card(stats, title, value, color)

    activity = make_card(page_container)
    activity.pack(fill="both", expand=True, pady=5)
    top = tk.Frame(activity, bg=WHITE)
    top.pack(fill="x", pady=(0, 10))
    make_label(top, "Recent Parking Activity", 13, TEXT, True).pack(side="left")
    make_button(top, "Refresh", BLUE, show_dashboard, 10).pack(side="right")

    table = make_table(activity, ("Plate", "Entry time", "Exit time", "Duration"), 12, (180,) * 4)
    for row in get_history()[:15]:
        table.insert("", "end", values=fmt(row)[1:])

    footer = tk.Frame(page_container, bg=BG)
    footer.pack(fill="x", pady=8)
    make_label(footer, "Parking status: " + str(occupied) + " vehicle(s) currently inside",
               10, MUTED, False, BG).pack(anchor="w")


def show_live_monitoring():
    global preview_label, captured_label, detection_label
    global plate_entry, camera_status_label, pause_button
    new_page("Live Monitoring")

    modes = tk.Frame(page_container, bg=BG)
    modes.pack(fill="x", pady=(0, 12))
    for i, (text, color, command) in enumerate((
            ("Real Camera", GREEN, open_camera), ("Entry Simulation", TEAL, lambda: simulate("entry")),
            ("Exit Simulation", BLUE, lambda: simulate("exit")), ("Image Test", ORANGE, load_image_test))):
        make_button(modes, text, color, command).pack(side="left", padx=(0, 6) if i == 0 else 3)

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
    camera_status_label = make_label(top, "Idle", 9, MUTED)
    camera_status_label.pack(side="right")

    preview_label = tk.Label(left, text="No source selected.\nPick a mode above.",
                             bg=DARK, fg="#C7D5E8", font=(FONT, 11))
    preview_label.pack(fill="both", expand=True)

    controls = tk.Frame(left, bg=WHITE)
    controls.pack(fill="x", pady=(10, 0))
    pause_button = make_button(controls, "Play / Pause", TEAL, pause_camera, 12)
    pause_button.pack(side="left", padx=3)
    make_button(controls, "Stop", RED, stop_camera, 10).pack(side="left", padx=3)
    make_button(controls, "Capture", ORANGE, capture_image, 10).pack(side="left", padx=3)
    make_button(controls, "Load File...", BLUE, load_image_test, 12).pack(side="left", padx=3)

    captured_card = make_card(right, 12)
    captured_card.pack(fill="x", pady=(0, 10))
    make_label(captured_card, "Captured frame", 12, TEXT, True).pack(anchor="w", pady=(0, 10))
    captured_label = tk.Label(captured_card, text="No frame captured yet.", bg=BG, fg=MUTED, width=30, height=9)
    captured_label.pack(fill="x")

    status_card = make_card(right, 12)
    status_card.pack(fill="both", expand=True)
    make_label(status_card, "Detection status", 12, TEXT, True).pack(anchor="w", pady=(0, 10))
    detection_label = tk.Label(status_card, text="Waiting for stream...", bg=WHITE, fg=MUTED,
                               justify="left", anchor="nw", font=(FONT, 10))
    detection_label.pack(fill="both", expand=True)

    plate_card = make_card(page_container, 10)
    plate_card.pack(fill="x", pady=(10, 0))
    make_label(plate_card, "Vehicle plate:", 10, TEXT, True).pack(side="left", padx=(0, 8))
    plate_entry = tk.Entry(plate_card, font=(FONT, 11), width=20, relief="solid", bd=1)
    plate_entry.pack(side="left", ipady=5, padx=4)
    make_button(plate_card, "Register Entry", GREEN, register_entry).pack(side="left", padx=5)
    make_button(plate_card, "Register Exit", RED, register_exit).pack(side="left", padx=5)


def show_vehicles():
    new_page("Vehicle Management")
    top = make_card(page_container)
    top.pack(fill="x", pady=(0, 12))
    make_label(top, "Manage registered vehicles", 13, TEXT, True).pack(anchor="w")
    actions = tk.Frame(top, bg=WHITE)
    actions.pack(fill="x", pady=(10, 0))
    make_label(actions, "Search plate:", 10, MUTED).pack(side="left")
    search = tk.Entry(actions, font=(FONT, 10), width=25)
    search.pack(side="left", padx=8, ipady=5)

    table_card = make_card(page_container)
    table_card.pack(fill="both", expand=True)
    table = make_table(table_card, ("Plate", "Status", "Last entry", "Last exit"), 15, (190,) * 4)

    def refresh():
        table.delete(*table.get_children())
        rows = query("""
            SELECT p.plaque,
                   CASE WHEN p.sortie IS NULL THEN 'Inside' ELSE 'Outside' END,
                   p.entree, p.sortie
            FROM pointage p
            INNER JOIN (SELECT plaque, MAX(id) AS last_id FROM pointage GROUP BY plaque) latest
                ON p.id = latest.last_id
            WHERE p.plaque LIKE %s
            ORDER BY p.id DESC
        """, ("%" + search.get().strip().upper() + "%",))
        for plate, status, entry, exit_time in rows:
            table.insert("", "end", values=(plate, status, entry, exit_time or "-"))

    def on_selected(action):
        selected = table.selection()
        if not selected:
            messagebox.showwarning("Vehicle", "Select a vehicle first.")
            return
        action(table.item(selected[0], "values")[0])

    make_button(actions, "Search", BLUE, refresh, 10).pack(side="left", padx=4)
    make_button(actions, "Refresh", TEAL, refresh, 10).pack(side="left", padx=4)
    make_button(actions, "New Entry", GREEN, lambda: on_selected(register_entry), 11).pack(side="left", padx=4)
    make_button(actions, "Register Exit", RED, lambda: on_selected(register_exit), 12).pack(side="left", padx=4)
    refresh()


def show_history():
    new_page("Parking History")
    top = make_card(page_container)
    top.pack(fill="x", pady=(0, 12))
    make_label(top, "Search and review all parking records", 13, TEXT, True).pack(anchor="w")
    tools = tk.Frame(top, bg=WHITE)
    tools.pack(fill="x", pady=(10, 0))
    make_label(tools, "License plate:", 10, MUTED).pack(side="left")
    search = tk.Entry(tools, font=(FONT, 10), width=25)
    search.pack(side="left", padx=8, ipady=5)

    table_card = make_card(page_container)
    table_card.pack(fill="both", expand=True)
    table = make_table(table_card, ("ID", "Plate", "Entry time", "Exit time", "Duration"), 16,
                       (55, 150, 210, 210, 130))

    def refresh():
        table.delete(*table.get_children())
        for row in get_history(search.get().strip().upper()):
            table.insert("", "end", values=fmt(row))

    def export_csv():
        rows = get_history(search.get().strip().upper())
        if not rows:
            messagebox.showinfo("Export", "There are no records to export.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV files", "*.csv")],
                                            initialfile="parking_history.csv")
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


def show_reports():
    new_page("Reports & Statistics")
    try:
        occupied, total, today_entries, today_exits = get_statistics()
        completed, average_seconds = query(
            "SELECT COUNT(*), AVG(TIMESTAMPDIFF(SECOND, entree, sortie)) "
            "FROM pointage WHERE sortie IS NOT NULL")[0]
    except mysql.connector.Error as error:
        messagebox.showerror("Reports", str(error))
        return

    average = "-"
    if average_seconds:
        seconds = int(average_seconds)
        average = str(seconds // 3600) + "h " + str((seconds % 3600) // 60) + "min"

    line = "---------------------------------------------\n"
    content = (
        "SMART PARKING TUNISIA - REPORT\n"
        "Generated on: " + datetime.now().strftime("%d/%m/%Y %H:%M") + "\n\n"
        + line + "PARKING OVERVIEW\n" + line +
        "Total parking records: " + str(total) + "\n"
        "Vehicles currently inside: " + str(occupied) + "\n"
        "Completed parking sessions: " + str(total - occupied) + "\n\n"
        + line + "TODAY'S ACTIVITY\n" + line +
        "Entries today: " + str(today_entries) + "\n"
        "Exits today: " + str(today_exits) + "\n\n"
        + line + "DURATION STATISTICS\n" + line +
        "Completed sessions: " + str(completed) + "\n"
        "Average parking duration: " + average + "\n\n"
        "Note: Financial revenue is not calculated because no tariff "
        "or payment field is currently stored in the database.\n"
    )

    report = make_card(page_container, 20)
    report.pack(fill="both", expand=True)
    make_label(report, "Parking Activity Report", 17, TEXT, True).pack(anchor="w", pady=(0, 15))
    report_text = tk.Text(report, font=(FONT, 11), bg="#F7F9FC", fg=TEXT, relief="flat",
                          height=18, padx=15, pady=15)
    report_text.pack(fill="both", expand=True)
    report_text.insert("1.0", content)
    report_text.config(state="disabled")

    def save_report():
        path = filedialog.asksaveasfilename(defaultextension=".txt", filetypes=[("Text files", "*.txt")],
                                            initialfile="parking_report.txt")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as file:
                file.write(content)
            messagebox.showinfo("Report", "Report saved successfully.")
        except OSError as error:
            messagebox.showerror("Report error", str(error))

    make_button(report, "Export Report", GREEN, save_report, 15).pack(anchor="e", pady=(12, 0))


def test_database():
    try:
        db.ping(reconnect=True, attempts=2, delay=1)
        messagebox.showinfo("Database", "MySQL connection is working.")
    except mysql.connector.Error as error:
        messagebox.showerror("Database", str(error))


def show_settings():
    new_page("Settings")
    settings = make_card(page_container, 22)
    settings.pack(fill="x", pady=(0, 12))
    make_label(settings, "Application Settings", 16, TEXT, True).pack(anchor="w", pady=(0, 15))
    make_label(settings, "Camera configuration", 11, TEXT, True).pack(anchor="w")

    row = tk.Frame(settings, bg=WHITE)
    row.pack(fill="x", pady=10)
    make_label(row, "Camera index:", 10, MUTED).pack(side="left")
    index_var = tk.StringVar(value=str(camera_index))
    tk.Entry(row, textvariable=index_var, font=(FONT, 10), width=8).pack(side="left", padx=10, ipady=5)

    def save_camera_setting():
        global camera_index
        try:
            new_index = int(index_var.get())
            if new_index < 0:
                raise ValueError
            camera_index = new_index
            messagebox.showinfo("Settings", "Camera index saved. Reopen the camera to apply it.")
        except ValueError:
            messagebox.showerror("Settings", "Camera index must be a positive integer.")

    make_button(settings, "Save Camera Setting", BLUE, save_camera_setting, 22).pack(anchor="w", pady=5)

    database_card = make_card(page_container, 22)
    database_card.pack(fill="x", pady=10)
    make_label(database_card, "Database Information", 15, TEXT, True).pack(anchor="w", pady=(0, 10))
    for line in ("Database: parking", "Host: localhost", "User: root", "Table: pointage",
                 "Connection: MySQL / XAMPP"):
        make_label(database_card, line, 10, MUTED).pack(anchor="w", pady=3)
    make_button(database_card, "Test Database Connection", TEAL, test_database, 25).pack(anchor="w", pady=12)


def show_about():
    new_page("About")
    about = make_card(page_container, 28)
    about.pack(fill="both", expand=True)
    make_label(about, "SMART PARKING TUNISIA", 22, BLUE, True).pack(anchor="center", pady=(35, 12))
    make_label(about, "Intelligent Parking Management System", 12, TEAL, True).pack(anchor="center", pady=5)
    description = (
        "Smart Parking Tunisia is a desktop application designed to simplify parking management.\n\n"
        "The application allows the user to monitor vehicles, recognize license plates, "
        "register vehicle entries and exits, and consult parking records.\n\n"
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
    make_label(about, description, 11, MUTED).pack(anchor="center", pady=25)


PAGES = {"Dashboard": show_dashboard, "Live Monitoring": show_live_monitoring,
         "Vehicle Management": show_vehicles, "Parking History": show_history,
         "Reports & Statistics": show_reports, "Settings": show_settings, "About": show_about}


def navigate(page):
    stop_camera()
    PAGES[page]()


def close_application():
    stop_camera()
    try:
        cur.close()
        if db.is_connected():
            db.close()
    except mysql.connector.Error:
        pass
    root.destroy()


# ---------- fenêtre principale ----------
sidebar = tk.Frame(root, bg=NAVY, width=165)
sidebar.pack(side="left", fill="y")
sidebar.pack_propagate(False)
tk.Label(sidebar, text="Smart Parking", font=(FONT, 14, "bold"), bg=NAVY, fg=WHITE).pack(anchor="w", padx=13, pady=(22, 4))
tk.Label(sidebar, text="Tunisia", font=(FONT, 9), bg=NAVY, fg="#A9BAD0").pack(anchor="w", padx=13)
make_button(sidebar, "SIMULATION MODE", ORANGE, lambda: simulate("entry"), 16).pack(padx=8, pady=18)
for name in PAGES:
    tk.Button(sidebar, text=name, command=lambda n=name: navigate(n), bg=NAVY, fg=WHITE,
              activebackground=BLUE, activeforeground=WHITE, font=(FONT, 9), relief="flat",
              anchor="w", padx=15, pady=12, cursor="hand2").pack(fill="x", padx=5, pady=2)
tk.Label(sidebar, text="● Smart Parking System", font=(FONT, 8), bg=NAVY, fg=ORANGE).pack(
    side="bottom", anchor="w", padx=10, pady=15)

content = tk.Frame(root, bg=BG)
content.pack(side="left", fill="both", expand=True)
header = tk.Frame(content, bg=BG)
header.pack(fill="x", padx=27, pady=(20, 12))
page_title = tk.Label(header, text="Dashboard", font=(FONT, 20, "bold"), bg=BG, fg=TEXT)
page_title.pack(side="left")
mode_label = tk.Label(header, text="MODE: NONE", font=(FONT, 8, "bold"), bg="#718096", fg=WHITE, padx=12, pady=7)
mode_label.pack(side="right")
page_container = tk.Frame(content, bg=BG)
page_container.pack(fill="both", expand=True, padx=27, pady=(0, 20))

style = ttk.Style()
style.theme_use("clam")
style.configure("Treeview", background=WHITE, foreground=TEXT, fieldbackground=WHITE,
                rowheight=32, font=(FONT, 9), borderwidth=0)
style.configure("Treeview.Heading", background="#EAF0F8", foreground=TEXT, font=(FONT, 9, "bold"), padding=8)
style.map("Treeview", background=[("selected", "#D8E9F7")], foreground=[("selected", TEXT)])

root.protocol("WM_DELETE_WINDOW", close_application)
show_dashboard()
root.mainloop()
