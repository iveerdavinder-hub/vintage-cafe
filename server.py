"""HTTP server and SQLite reservation backend for Vintage Cafe."""

from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
from urllib.parse import parse_qs, quote, urlparse

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "reservations.db"
BACKUP_DIR = BASE_DIR / "backups"
BUSINESS_JSON_PATH = BASE_DIR / "business.json"
HOST = "127.0.0.1"
PORT = 8000

SLOT_CAPACITY_TABLES = 6
ALLOWED_STATUSES = ("confirmed", "seated", "completed", "cancelled")
ALLOWED_ORDER_STATUSES = ("pending", "preparing", "served", "completed", "cancelled")
ALLOWED_ORDER_TYPES = ("Dine-in", "Takeaway", "Table Service")
ALLOWED_MENU_CATEGORIES = ("plates", "drinks", "celebrations")
SESSION_COOKIE_NAME = "vc_session"
GUEST_COOKIE_NAME = "vc_guest"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 60 * 60
GUEST_MAX_AGE_SECONDS = 24 * 60 * 60
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DEFAULT_MENU_SEED = (
    (
        "MNU-0101",
        "Olive & Paneer Pizza",
        "plates",
        "Freshly Baked",
        "Golden cheese-baked crust topped with seasoned paneer cubes, black olives, green capsicum, and sliced onions.",
        "Pricing in-cafe",
        "/assets/gallery/cheese-pizza.jpg",
    ),
    (
        "MNU-0102",
        "Vegetable Cheese Pizza",
        "plates",
        "Hot From Oven",
        "Melted mozzarella pull with crisp capsicum and onions, baked to order for sharing around the table.",
        "Pricing in-cafe",
        "/assets/gallery/pizza-pull.jpg",
    ),
    (
        "MNU-0103",
        "Club Sandwich & Ice Cream",
        "plates",
        "Dine-In Platter",
        "Toasted layered vegetable club sandwich paired with two bowls of chocolate-drizzled vanilla ice cream.",
        "Pricing in-cafe",
        "/assets/gallery/club-sandwich.jpg",
    ),
    (
        "MNU-0104",
        "Chocolate-Swirl Cold Coffee",
        "drinks",
        "100% Pure Milk",
        "Signature chilled coffee prepared with 100% pure milk and finished with rich chocolate swirls.",
        "Pricing in-cafe",
        "/assets/gallery/cold-coffee-duo.jpg",
    ),
    (
        "MNU-0105",
        "Iced Chocolate Coffee",
        "drinks",
        "Evening Pour",
        "Tall chocolate-drizzled cold coffee crafted for unhurried afternoon and evening catch-ups.",
        "Pricing in-cafe",
        "/assets/gallery/iced-mocha.jpg",
    ),
    (
        "MNU-0106",
        "Rose-Petal Celebration Mocktails",
        "drinks",
        "Table Pairing",
        "Chilled blue mocktails garnished with fresh rose petals, served alongside candlelit table settings.",
        "Pricing in-cafe",
        "/assets/gallery/celebration-mocktails.jpg",
    ),
    (
        "MNU-0107",
        "Birthday & Anniversary Setup",
        "celebrations",
        "Private Table",
        "Custom decorated celebration table with candles, fresh rose petals, balloons, flowers, and celebration cake.",
        "Ask in-cafe",
        "/assets/gallery/celebration-table.jpg",
    ),
)
ALLOWED_SLOTS = (
    "12:00 PM",
    "1:00 PM",
    "2:30 PM",
    "4:00 PM",
    "5:30 PM",
    "6:30 PM",
    "7:15 PM",
)
PARTY_OPTIONS = {
    "2 Guests": 2,
    "4 Guests": 4,
    "6 Guests": 6,
    "8+ Group": 8,
}
BLOCKED_EXTENSIONS = {".py", ".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3"}
REF_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def get_connection() -> sqlite3.Connection:
    """Open a SQLite connection with row dict access."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create the reservations table and indexes if they do not exist."""
    with get_connection() as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS reservations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ref_code TEXT UNIQUE NOT NULL,
                guests TEXT NOT NULL,
                party_count INTEGER NOT NULL,
                res_date TEXT NOT NULL,
                res_time TEXT NOT NULL,
                name TEXT NOT NULL,
                phone TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'confirmed',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_reservations_slot
            ON reservations (res_date, res_time, status);
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_ref TEXT UNIQUE NOT NULL,
                customer_name TEXT NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                order_type TEXT NOT NULL DEFAULT 'Dine-in',
                table_label TEXT NOT NULL DEFAULT '',
                items_text TEXT NOT NULL,
                total_amount REAL NOT NULL DEFAULT 0,
                notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_orders_status
            ON orders (status, id);
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS menu_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_ref TEXT UNIQUE NOT NULL,
                name TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'plates',
                tag TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                price_label TEXT NOT NULL DEFAULT 'Pricing in-cafe',
                image_url TEXT NOT NULL DEFAULT '',
                available INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_menu_category
            ON menu_items (category, available, sort_order, id);
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_ref TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                phone TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                token_hash TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            );
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_user_sessions_expires
            ON user_sessions (expires_at, user_id);
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS app_meta (
                meta_key TEXT PRIMARY KEY,
                meta_value TEXT NOT NULL
            );
            """
        )
        seeded = conn.execute(
            "SELECT meta_value FROM app_meta WHERE meta_key = 'menu_seeded_v1'"
        ).fetchone()
        if not seeded:
            now_iso = datetime.now(timezone.utc).isoformat()
            existing_count = conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]
            if existing_count == 0:
                for idx, item in enumerate(DEFAULT_MENU_SEED):
                    conn.execute(
                        """
                        INSERT INTO menu_items (
                            item_ref, name, category, tag, description, price_label,
                            image_url, available, sort_order, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (*item, idx, now_iso, now_iso),
                    )
            conn.execute(
                "INSERT OR REPLACE INTO app_meta (meta_key, meta_value) VALUES ('menu_seeded_v1', '1')"
            )


def serialize_menu_item(row: sqlite3.Row) -> dict:
    """Convert a menu_items SQLite row into the API dictionary."""
    return {
        "ref": row["item_ref"],
        "name": row["name"],
        "category": row["category"],
        "tag": row["tag"],
        "description": row["description"],
        "priceLabel": row["price_label"],
        "imageUrl": row["image_url"],
        "available": bool(row["available"]),
        "sortOrder": int(row["sort_order"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def hash_password(password: str, salt_hex: str | None = None) -> str:
    """Derive a salted PBKDF2-SHA256 password hash string."""
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-SHA256 string."""
    parts = (stored_hash or "").split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    expected = hash_password(password, salt_hex=parts[1])
    return hmac.compare_digest(expected, stored_hash)


def hash_session_token(raw_token: str) -> str:
    """Compute a SHA-256 hex digest for a raw session cookie token."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_user_ref(conn: sqlite3.Connection) -> str:
    """Generate a unique user reference code like USR-48K9."""
    for _ in range(20):
        code = "USR-" + "".join(secrets.choice(REF_CHARS) for _ in range(4))
        exists = conn.execute(
            "SELECT 1 FROM users WHERE user_ref = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    raise RuntimeError("Failed to generate a unique user reference.")


def serialize_user(row: sqlite3.Row) -> dict:
    """Convert a users SQLite row into a safe public user object."""
    return {
        "ref": row["user_ref"],
        "fullName": row["full_name"],
        "email": row["email"],
        "phone": row["phone"],
        "createdAt": row["created_at"],
    }


def sanitize_next_path(raw_next: str | None) -> str:
    """Keep post-auth redirects constrained to safe local paths."""
    candidate = str(raw_next or "").strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return "/"
    if candidate.startswith("/signup") or candidate.startswith("/login"):
        return "/"
    return candidate


def validate_signup_payload(payload: dict) -> tuple[dict, dict]:
    """Validate signup fields and return (cleaned, errors)."""
    errors: dict[str, str] = {}
    cleaned: dict[str, str] = {}

    full_name = str(payload.get("fullName") or payload.get("name") or "").strip()
    if len(full_name) < 2 or len(full_name) > 80:
        errors["fullName"] = "Please enter your full name (2 to 80 characters)."
    else:
        cleaned["full_name"] = full_name

    email = str(payload.get("email") or "").strip().lower()
    if not email or len(email) > 120 or not EMAIL_RE.fullmatch(email):
        errors["email"] = "Please enter a valid email address."
    else:
        cleaned["email"] = email

    phone = re.sub(r"\s+", " ", str(payload.get("phone") or "").strip())
    if phone:
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10 or len(digits) > 15 or len(phone) > 25:
            errors["phone"] = "Enter a valid phone number or leave it blank."
        else:
            cleaned["phone"] = phone
    else:
        cleaned["phone"] = ""

    password = str(payload.get("password") or "")
    if len(password) < 6 or len(password) > 128:
        errors["password"] = "Password must be at least 6 characters long."
    else:
        cleaned["password"] = password

    return cleaned, errors


def create_user_session(conn: sqlite3.Connection, user_id: int) -> str:
    """Create a persistent session token row and return the raw cookie token."""
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=SESSION_MAX_AGE_SECONDS)
    conn.execute("DELETE FROM user_sessions WHERE expires_at <= ?", (now.isoformat(),))
    conn.execute(
        """
        INSERT INTO user_sessions (token_hash, user_id, created_at, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (hash_session_token(raw_token), user_id, now.isoformat(), expires.isoformat()),
    )
    return raw_token


def generate_menu_ref(conn: sqlite3.Connection) -> str:
    """Generate a unique menu item reference like MNU-48K9."""
    for _ in range(20):
        suffix = "".join(secrets.choice(REF_CHARS) for _ in range(4))
        code = f"MNU-{suffix}"
        exists = conn.execute(
            "SELECT 1 FROM menu_items WHERE item_ref = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    raise RuntimeError("Failed to generate a unique menu reference.")


def validate_menu_payload(payload: dict, require_all: bool = True) -> tuple[dict, dict]:
    """Validate and normalize menu item fields; return (cleaned, errors)."""
    errors: dict[str, str] = {}
    cleaned: dict = {}

    if require_all or "name" in payload:
        name = re.sub(r"\s+", " ", str(payload.get("name", "")).strip())
        if len(name) < 2 or len(name) > 100:
            errors["name"] = "Please enter a dish or drink name (2–100 characters)."
        else:
            cleaned["name"] = name

    if require_all or "category" in payload:
        cat = str(payload.get("category", "plates")).strip().lower() or "plates"
        if cat not in ALLOWED_MENU_CATEGORIES:
            errors["category"] = "Select a valid category (plates, drinks, or celebrations)."
        else:
            cleaned["category"] = cat

    if require_all or "tag" in payload:
        tag = re.sub(r"\s+", " ", str(payload.get("tag", "")).strip())
        if len(tag) > 40:
            errors["tag"] = "Tag must be 40 characters or fewer."
        else:
            cleaned["tag"] = tag

    if require_all or "description" in payload:
        desc = re.sub(r"\s+", " ", str(payload.get("description", "")).strip())
        if len(desc) > 400:
            errors["description"] = "Description must be 400 characters or fewer."
        else:
            cleaned["description"] = desc

    if require_all or "priceLabel" in payload:
        pl = re.sub(r"\s+", " ", str(payload.get("priceLabel", "")).strip())
        if not pl:
            pl = "Pricing in-cafe"
        if len(pl) > 40:
            errors["priceLabel"] = "Price label must be 40 characters or fewer."
        else:
            cleaned["price_label"] = pl

    if require_all or "imageUrl" in payload:
        img = str(payload.get("imageUrl", "")).strip()
        if img and not (img.startswith("/assets/") or img.startswith("https://") or img.startswith("http://")):
            errors["imageUrl"] = "Use an /assets/... path or an http(s):// image URL."
        elif len(img) > 300:
            errors["imageUrl"] = "Image URL must be 300 characters or fewer."
        else:
            cleaned["image_url"] = img

    if "available" in payload:
        raw_avail = payload.get("available")
        if isinstance(raw_avail, bool):
            cleaned["available"] = 1 if raw_avail else 0
        elif str(raw_avail).strip().lower() in ("1", "true", "yes"):
            cleaned["available"] = 1
        elif str(raw_avail).strip().lower() in ("0", "false", "no"):
            cleaned["available"] = 0
        else:
            errors["available"] = "Availability must be true or false."
    elif require_all:
        cleaned["available"] = 1

    return cleaned, errors


def serialize_order(row: sqlite3.Row) -> dict:
    """Convert an order SQLite row into the API dictionary."""
    return {
        "ref": row["order_ref"],
        "customerName": row["customer_name"],
        "phone": row["phone"],
        "orderType": row["order_type"],
        "tableLabel": row["table_label"],
        "items": row["items_text"],
        "totalAmount": float(row["total_amount"]),
        "notes": row["notes"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def generate_order_ref(conn: sqlite3.Connection) -> str:
    """Generate a unique order reference like ORD-48K9."""
    for _ in range(20):
        suffix = "".join(secrets.choice(REF_CHARS) for _ in range(4))
        code = f"ORD-{suffix}"
        exists = conn.execute(
            "SELECT 1 FROM orders WHERE order_ref = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    raise RuntimeError("Failed to generate a unique order reference.")


def validate_order_payload(payload: dict, require_all: bool = True) -> tuple[dict, dict]:
    """Validate and normalize order fields; return (cleaned, errors)."""
    errors: dict[str, str] = {}
    cleaned: dict = {}

    if require_all or "customerName" in payload:
        cname = re.sub(r"\s+", " ", str(payload.get("customerName", "")).strip())
        if len(cname) < 2 or len(cname) > 100:
            errors["customerName"] = "Please enter customer name (2–100 characters)."
        else:
            cleaned["customer_name"] = cname

    if require_all or "phone" in payload:
        phone = re.sub(r"\s+", " ", str(payload.get("phone", "")).strip())
        if phone:
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 10 or len(digits) > 15 or len(phone) > 25:
                errors["phone"] = "Enter a valid phone number or leave blank."
            else:
                cleaned["phone"] = phone
        else:
            cleaned["phone"] = ""

    if require_all or "orderType" in payload:
        otype = str(payload.get("orderType", "Dine-in")).strip() or "Dine-in"
        if otype not in ALLOWED_ORDER_TYPES:
            errors["orderType"] = "Select a valid order type."
        else:
            cleaned["order_type"] = otype

    if require_all or "tableLabel" in payload:
        tlabel = str(payload.get("tableLabel", "")).strip()
        if len(tlabel) > 40:
            errors["tableLabel"] = "Table label must be 40 characters or fewer."
        else:
            cleaned["table_label"] = tlabel

    if require_all or "items" in payload:
        items = str(payload.get("items", "")).strip()
        if len(items) < 2 or len(items) > 1000:
            errors["items"] = "Please list ordered items (2–1000 characters)."
        else:
            cleaned["items_text"] = items

    if require_all or "totalAmount" in payload:
        raw_total = payload.get("totalAmount", 0)
        try:
            amt = float(raw_total if raw_total != "" else 0)
            if amt < 0 or amt > 1_000_000:
                errors["totalAmount"] = "Enter a valid non-negative amount."
            else:
                cleaned["total_amount"] = round(amt, 2)
        except (TypeError, ValueError):
            errors["totalAmount"] = "Enter a valid numeric amount."

    if require_all or "notes" in payload:
        notes = str(payload.get("notes", "")).strip()
        if len(notes) > 500:
            errors["notes"] = "Notes must be 500 characters or fewer."
        else:
            cleaned["notes"] = notes

    return cleaned, errors


def read_business_data() -> dict:
    """Load business.json metadata if present."""
    if not BUSINESS_JSON_PATH.exists():
        return {}
    try:
        return json.loads(BUSINESS_JSON_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def build_full_export(conn: sqlite3.Connection) -> dict:
    """Collect all reservations, orders, menu items, and business metadata into one JSON dict."""
    res_rows = conn.execute("SELECT * FROM reservations ORDER BY id ASC").fetchall()
    ord_rows = conn.execute("SELECT * FROM orders ORDER BY id ASC").fetchall()
    menu_rows = conn.execute("SELECT * FROM menu_items ORDER BY sort_order ASC, id ASC").fetchall()
    reservations = [serialize_reservation(r) for r in res_rows]
    orders = [serialize_order(o) for o in ord_rows]
    menu_items = [serialize_menu_item(m) for m in menu_rows]
    return {
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "database": DB_PATH.name,
        "business": read_business_data(),
        "counts": {
            "reservations": len(reservations),
            "orders": len(orders),
            "menuItems": len(menu_items),
        },
        "reservations": reservations,
        "orders": orders,
        "menuItems": menu_items,
    }


def write_sqlite_snapshot(dest_path: Path) -> None:
    """Safely write a consistent SQLite snapshot to dest_path using sqlite3.backup."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with get_connection() as src_conn:
        dst_conn = sqlite3.connect(dest_path, timeout=10)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()


def list_saved_backups() -> list[dict]:
    """List saved backup snapshots from BACKUP_DIR newest-first."""
    if not BACKUP_DIR.exists():
        return []
    entries: list[dict] = []
    for path in sorted(BACKUP_DIR.iterdir(), reverse=True):
        if not path.is_file() or path.suffix.lower() not in {".db", ".json"}:
            continue
        stat = path.stat()
        entries.append(
            {
                "file": path.name,
                "format": path.suffix.lstrip(".").lower(),
                "sizeBytes": stat.st_size,
                "modifiedAt": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return entries


def serialize_reservation(row: sqlite3.Row) -> dict:
    """Convert a SQLite row into the API reservation dictionary."""
    return {
        "ref": row["ref_code"],
        "guests": row["guests"],
        "partyCount": row["party_count"],
        "date": row["res_date"],
        "time": row["res_time"],
        "name": row["name"],
        "phone": row["phone"],
        "notes": row["notes"],
        "status": row["status"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def generate_ref_code(conn: sqlite3.Connection) -> str:
    """Generate a unique booking reference like VC-48K9."""
    for _ in range(20):
        suffix = "".join(secrets.choice(REF_CHARS) for _ in range(4))
        code = f"VC-{suffix}"
        exists = conn.execute(
            "SELECT 1 FROM reservations WHERE ref_code = ?", (code,)
        ).fetchone()
        if not exists:
            return code
    raise RuntimeError("Failed to generate a unique reservation reference.")


def validate_payload(payload: dict, require_all: bool = True) -> tuple[dict, dict]:
    """Validate and normalize reservation fields; return (cleaned, errors)."""
    errors: dict[str, str] = {}
    cleaned: dict = {}

    today_str = date.today().isoformat()

    if require_all or "date" in payload:
        res_date = str(payload.get("date", "")).strip()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", res_date):
            errors["date"] = "Please choose a valid date."
        else:
            try:
                parsed = date.fromisoformat(res_date)
                if parsed.isoformat() < today_str:
                    errors["date"] = "Please choose today or an upcoming date."
                else:
                    cleaned["res_date"] = parsed.isoformat()
            except ValueError:
                errors["date"] = "Please choose a valid date."

    if require_all or "time" in payload:
        res_time = str(payload.get("time", "")).strip()
        if res_time not in ALLOWED_SLOTS:
            errors["time"] = "Please select an available time slot."
        else:
            cleaned["res_time"] = res_time

    if require_all or "guests" in payload:
        guests = str(payload.get("guests", "")).strip()
        if guests not in PARTY_OPTIONS:
            errors["guests"] = "Please select a valid party size."
        else:
            cleaned["guests"] = guests
            cleaned["party_count"] = PARTY_OPTIONS[guests]

    if require_all or "name" in payload:
        name = re.sub(r"\s+", " ", str(payload.get("name", "")).strip())
        if len(name) < 2 or len(name) > 100:
            errors["name"] = "Please enter your name (2–100 characters)."
        else:
            cleaned["name"] = name

    if require_all or "phone" in payload:
        phone = re.sub(r"\s+", " ", str(payload.get("phone", "")).strip())
        digits = re.sub(r"\D", "", phone)
        if len(digits) < 10 or len(digits) > 15 or len(phone) > 25:
            errors["phone"] = "Please enter a valid 10-digit phone number."
        else:
            cleaned["phone"] = phone

    if require_all or "notes" in payload:
        notes = str(payload.get("notes", "")).strip()
        if len(notes) > 500:
            errors["notes"] = "Notes must be 500 characters or fewer."
        else:
            cleaned["notes"] = notes

    return cleaned, errors


def slot_availability(conn: sqlite3.Connection, res_date: str) -> list[dict]:
    """Return remaining table counts for each slot on a given date."""
    rows = conn.execute(
        """
        SELECT res_time, COUNT(*) AS booked
        FROM reservations
        WHERE res_date = ? AND status IN ('confirmed', 'seated')
        GROUP BY res_time
        """,
        (res_date,),
    ).fetchall()
    booked_map = {row["res_time"]: int(row["booked"]) for row in rows}
    return [
        {
            "time": slot,
            "booked": booked_map.get(slot, 0),
            "remaining": max(0, SLOT_CAPACITY_TABLES - booked_map.get(slot, 0)),
            "available": booked_map.get(slot, 0) < SLOT_CAPACITY_TABLES,
        }
        for slot in ALLOWED_SLOTS
    ]


class CafeRequestHandler(SimpleHTTPRequestHandler):
    """Serves static website assets and the /api/* reservation endpoints."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        if getattr(self, "_no_store_response", False):
            self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def send_json(
        self,
        status: int,
        body: dict,
        extra_headers: list[tuple[str, str]] | dict[str, str] | None = None,
    ) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            items = extra_headers.items() if isinstance(extra_headers, dict) else extra_headers
            for k, v in items:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _get_cookie(self, name: str) -> str:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return ""
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except Exception:
            return ""
        morsel = jar.get(name)
        return morsel.value.strip() if morsel else ""

    def get_session_token(self) -> str:
        return self._get_cookie(SESSION_COOKIE_NAME)

    def is_guest_browsing(self) -> bool:
        return self._get_cookie(GUEST_COOKIE_NAME) == "1"

    def get_authenticated_user(self) -> dict | None:
        raw_token = self.get_session_token()
        if not raw_token:
            return None
        now_iso = datetime.now(timezone.utc).isoformat()
        with get_connection() as conn:
            row = conn.execute(
                """
                SELECT u.*
                FROM user_sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ?
                """,
                (hash_session_token(raw_token), now_iso),
            ).fetchone()
        return serialize_user(row) if row else None

    def has_site_access(self) -> bool:
        return bool(self.get_authenticated_user()) or self.is_guest_browsing()

    @staticmethod
    def build_session_cookie(raw_token: str, max_age: int = SESSION_MAX_AGE_SECONDS) -> str:
        return f"{SESSION_COOKIE_NAME}={raw_token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"

    @staticmethod
    def build_guest_cookie(val: str = "1", max_age: int = GUEST_MAX_AGE_SECONDS) -> str:
        return f"{GUEST_COOKIE_NAME}={val}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"

    def redirect_to(self, location: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def read_json_body(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > 32_768:
            return None
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def is_blocked_static_path(self, path: str) -> bool:
        target = Path(path.lstrip("/"))
        if any(part.startswith(".") for part in target.parts):
            return True
        if target.parts and target.parts[0].lower() == "backups":
            return True
        return target.suffix.lower() in BLOCKED_EXTENSIONS

    def send_file_download(self, raw: bytes, filename: str, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self.send_json(HTTPStatus.OK, {"ok": True, "service": "vintage-cafe-reservations"})
            return

        if path == "/api/auth/me":
            user = self.get_authenticated_user()
            is_guest = (user is None) and self.is_guest_browsing()
            self.send_json(
                HTTPStatus.OK,
                {"authenticated": bool(user), "guest": is_guest, "user": user},
            )
            return

        if path == "/api/availability":
            qs = parse_qs(parsed.query)
            req_date = (qs.get("date") or [date.today().isoformat()])[0].strip()
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", req_date):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid date format."})
                return
            with get_connection() as conn:
                slots = slot_availability(conn, req_date)
            self.send_json(HTTPStatus.OK, {"date": req_date, "slots": slots})
            return

        if path == "/api/reservations":
            qs = parse_qs(parsed.query)
            req_date = (qs.get("date") or [""])[0].strip()
            req_status = (qs.get("status") or [""])[0].strip().lower()
            req_q = (qs.get("q") or [""])[0].strip().lower()

            clauses: list[str] = []
            params: list[str] = []
            if req_date:
                clauses.append("res_date = ?")
                params.append(req_date)
            if req_status and req_status in ALLOWED_STATUSES:
                clauses.append("status = ?")
                params.append(req_status)
            if req_q:
                like = f"%{req_q}%"
                clauses.append("(LOWER(ref_code) LIKE ? OR LOWER(name) LIKE ? OR LOWER(phone) LIKE ?)")
                params.extend([like, like, like])

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with get_connection() as conn:
                rows = conn.execute(
                    f"SELECT * FROM reservations {where_sql} ORDER BY res_date DESC, id DESC LIMIT 250",
                    params,
                ).fetchall()
                stat_rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt, COALESCE(SUM(party_count), 0) AS guests FROM reservations GROUP BY status"
                ).fetchall()

            counts = {s: 0 for s in ALLOWED_STATUSES}
            active_guests = 0
            seated_guests = 0
            arrived_guests = 0
            for sr in stat_rows:
                st = sr["status"]
                if st in counts:
                    counts[st] = int(sr["cnt"])
                if st in ("confirmed", "seated"):
                    active_guests += int(sr["guests"])
                if st == "seated":
                    seated_guests += int(sr["guests"])
                if st in ("seated", "completed"):
                    arrived_guests += int(sr["guests"])

            self.send_json(
                HTTPStatus.OK,
                {
                    "reservations": [serialize_reservation(r) for r in rows],
                    "stats": {
                        "total": sum(counts.values()),
                        "confirmed": counts["confirmed"],
                        "seated": counts["seated"],
                        "completed": counts["completed"],
                        "cancelled": counts["cancelled"],
                        "activeGuests": active_guests,
                        "seatedGuests": seated_guests,
                        "arrivedGuests": arrived_guests,
                        "arrivedBookings": counts["seated"] + counts["completed"],
                    },
                },
            )
            return

        if path.startswith("/api/reservations/"):
            ref = path.removeprefix("/api/reservations/").strip().upper()
            if not re.fullmatch(r"VC-[A-Z0-9]{4,8}", ref):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid reservation reference."})
                return
            with get_connection() as conn:
                row = conn.execute(
                    "SELECT * FROM reservations WHERE ref_code = ?", (ref,)
                ).fetchone()
            if not row:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Reservation not found."})
                return
            self.send_json(HTTPStatus.OK, {"reservation": serialize_reservation(row)})
            return

        if path == "/api/orders":
            qs = parse_qs(parsed.query)
            req_status = (qs.get("status") or [""])[0].strip().lower()
            req_q = (qs.get("q") or [""])[0].strip().lower()
            clauses: list[str] = []
            params: list[str] = []
            if req_status and req_status in ALLOWED_ORDER_STATUSES:
                clauses.append("status = ?")
                params.append(req_status)
            if req_q:
                like = f"%{req_q}%"
                clauses.append("(LOWER(order_ref) LIKE ? OR LOWER(customer_name) LIKE ? OR LOWER(items_text) LIKE ? OR LOWER(phone) LIKE ?)")
                params.extend([like, like, like, like])
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with get_connection() as conn:
                rows = conn.execute(
                    f"SELECT * FROM orders {where_sql} ORDER BY id DESC LIMIT 250",
                    params,
                ).fetchall()
                stat_rows = conn.execute(
                    "SELECT status, COUNT(*) AS cnt, COALESCE(SUM(total_amount), 0) AS amt FROM orders GROUP BY status"
                ).fetchall()

            counts = {s: 0 for s in ALLOWED_ORDER_STATUSES}
            revenue = 0.0
            for sr in stat_rows:
                st = sr["status"]
                if st in counts:
                    counts[st] = int(sr["cnt"])
                if st != "cancelled":
                    revenue += float(sr["amt"])

            self.send_json(
                HTTPStatus.OK,
                {
                    "orders": [serialize_order(r) for r in rows],
                    "stats": {
                        "total": sum(counts.values()),
                        "pending": counts["pending"],
                        "preparing": counts["preparing"],
                        "served": counts["served"],
                        "completed": counts["completed"],
                        "cancelled": counts["cancelled"],
                        "revenue": round(revenue, 2),
                    },
                },
            )
            return

        if path == "/api/menu":
            qs = parse_qs(parsed.query)
            req_cat = (qs.get("category") or [""])[0].strip().lower()
            req_q = (qs.get("q") or [""])[0].strip().lower()
            req_avail = (qs.get("available") or [""])[0].strip().lower()
            clauses: list[str] = []
            params: list = []
            if req_cat and req_cat in ALLOWED_MENU_CATEGORIES:
                clauses.append("category = ?")
                params.append(req_cat)
            if req_avail in ("1", "true"):
                clauses.append("available = 1")
            elif req_avail in ("0", "false"):
                clauses.append("available = 0")
            if req_q:
                like = f"%{req_q}%"
                clauses.append("(LOWER(item_ref) LIKE ? OR LOWER(name) LIKE ? OR LOWER(tag) LIKE ? OR LOWER(description) LIKE ?)")
                params.extend([like, like, like, like])
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            with get_connection() as conn:
                rows = conn.execute(
                    f"SELECT * FROM menu_items {where_sql} ORDER BY sort_order ASC, id ASC LIMIT 250",
                    params,
                ).fetchall()
                stat_rows = conn.execute(
                    "SELECT category, available, COUNT(*) AS cnt FROM menu_items GROUP BY category, available"
                ).fetchall()

            cat_counts = {c: 0 for c in ALLOWED_MENU_CATEGORIES}
            avail_count = 0
            hidden_count = 0
            for sr in stat_rows:
                cnt = int(sr["cnt"])
                cat = sr["category"]
                if cat in cat_counts:
                    cat_counts[cat] += cnt
                if int(sr["available"]) == 1:
                    avail_count += cnt
                else:
                    hidden_count += cnt

            self.send_json(
                HTTPStatus.OK,
                {
                    "items": [serialize_menu_item(r) for r in rows],
                    "stats": {
                        "total": avail_count + hidden_count,
                        "available": avail_count,
                        "hidden": hidden_count,
                        "plates": cat_counts["plates"],
                        "drinks": cat_counts["drinks"],
                        "celebrations": cat_counts["celebrations"],
                    },
                },
            )
            return

        if path == "/api/backup/json":
            with get_connection() as conn:
                bundle = build_full_export(conn)
            raw = json.dumps(bundle, indent=2).encode("utf-8")
            fname = f"vintage-cafe-data-{date.today().isoformat()}.json"
            self.send_file_download(raw, fname, "application/json; charset=utf-8")
            return

        if path == "/api/backup/db":
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_db = Path(tmpdir) / "snapshot.db"
                write_sqlite_snapshot(tmp_db)
                raw = tmp_db.read_bytes()
            fname = f"vintage-cafe-backup-{date.today().isoformat()}.db"
            self.send_file_download(raw, fname, "application/octet-stream")
            return

        if path == "/api/backups":
            with get_connection() as conn:
                res_count = conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
                ord_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
                menu_count = conn.execute("SELECT COUNT(*) FROM menu_items").fetchone()[0]
            self.send_json(
                HTTPStatus.OK,
                {
                    "backups": list_saved_backups(),
                    "database": {
                        "file": DB_PATH.name,
                        "sizeBytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
                        "reservations": int(res_count),
                        "orders": int(ord_count),
                        "menuItems": int(menu_count),
                    },
                },
            )
            return

        if path == "/api/backups/download":
            qs = parse_qs(parsed.query)
            fname = (qs.get("file") or [""])[0].strip()
            if not re.fullmatch(r"vintage-cafe-\d{8}-\d{6}\.(db|json)", fname):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid backup filename."})
                return
            target = BACKUP_DIR / fname
            if not target.is_file():
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Backup file not found."})
                return
            ctype = "application/json; charset=utf-8" if fname.endswith(".json") else "application/octet-stream"
            self.send_file_download(target.read_bytes(), fname, ctype)
            return

        if path.startswith("/api/"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
            return

        if self.is_blocked_static_path(path):
            self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
            return

        if path in {"/reserve", "/reserve/", "/reserve.html"}:
            self.redirect_to("/")
            return
        if path in {"/signup", "/signup/", "/login", "/login/"}:
            self._no_store_response = True
            qs = parse_qs(parsed.query)
            next_target = sanitize_next_path((qs.get("next") or ["/"])[0])
            switch_mode = (qs.get("switch") or [""])[0] == "1"
            if not switch_mode and self.get_authenticated_user():
                self.redirect_to(next_target)
                return
            self.path = "/signup.html"
        elif path in {"/", "/index.html", "/menu", "/menu/", "/menu.html"}:
            self._no_store_response = True
            if not self.has_site_access():
                requested = "/" if path in {"/", "/index.html"} else "/menu"
                dest = "/signup" if requested == "/" else f"/signup?next={quote(requested)}"
                self.redirect_to(dest)
                return
            if path in {"/menu", "/menu/"}:
                self.path = "/menu.html"
        elif path in {"/admin", "/admin/", "/signup.html"}:
            self._no_store_response = True
            if path in {"/admin", "/admin/"}:
                self.path = "/admin.html"

        super().do_GET()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/auth/signup":
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            cleaned, errors = validate_signup_payload(payload)
            if errors:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please review the highlighted fields.", "errors": errors},
                )
                return
            now_iso = datetime.now(timezone.utc).isoformat()
            pw_hash = hash_password(cleaned["password"])
            next_url = sanitize_next_path(payload.get("next"))
            with get_connection() as conn:
                existing = conn.execute(
                    "SELECT id FROM users WHERE email = ?", (cleaned["email"],)
                ).fetchone()
                if existing:
                    self.send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "error": "An account with this email already exists. Please sign in.",
                            "errors": {"email": "This email is already registered."},
                        },
                    )
                    return
                user_ref = generate_user_ref(conn)
                cur = conn.execute(
                    """
                    INSERT INTO users (
                        user_ref, full_name, email, phone, password_hash, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_ref,
                        cleaned["full_name"],
                        cleaned["email"],
                        cleaned["phone"],
                        pw_hash,
                        now_iso,
                    ),
                )
                user_id = cur.lastrowid
                raw_token = create_user_session(conn, int(user_id))
                row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            self.send_json(
                HTTPStatus.CREATED,
                {"user": serialize_user(row), "redirect": next_url},
                extra_headers=[
                    ("Set-Cookie", self.build_session_cookie(raw_token)),
                    ("Set-Cookie", self.build_guest_cookie("", max_age=0)),
                ],
            )
            return

        if parsed.path == "/api/auth/guest":
            payload = self.read_json_body() or {}
            next_url = sanitize_next_path(payload.get("next"))
            self.send_json(
                HTTPStatus.OK,
                {"guest": True, "redirect": next_url},
                extra_headers={"Set-Cookie": self.build_guest_cookie("1")},
            )
            return

        if parsed.path == "/api/auth/login":
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            email = str(payload.get("email") or "").strip().lower()
            password = str(payload.get("password") or "")
            next_url = sanitize_next_path(payload.get("next"))
            if not email or not password:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please enter both your email and password."},
                )
                return
            with get_connection() as conn:
                row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
                if not row or not verify_password(password, row["password_hash"]):
                    self.send_json(
                        HTTPStatus.UNAUTHORIZED,
                        {"error": "Invalid email or password."},
                    )
                    return
                raw_token = create_user_session(conn, int(row["id"]))
            self.send_json(
                HTTPStatus.OK,
                {"user": serialize_user(row), "redirect": next_url},
                extra_headers=[
                    ("Set-Cookie", self.build_session_cookie(raw_token)),
                    ("Set-Cookie", self.build_guest_cookie("", max_age=0)),
                ],
            )
            return

        if parsed.path == "/api/auth/logout":
            raw_token = self.get_session_token()
            if raw_token:
                with get_connection() as conn:
                    conn.execute(
                        "DELETE FROM user_sessions WHERE token_hash = ?",
                        (hash_session_token(raw_token),),
                    )
            self.send_json(
                HTTPStatus.OK,
                {"ok": True, "redirect": "/signup"},
                extra_headers=[
                    ("Set-Cookie", self.build_session_cookie("", max_age=0)),
                    ("Set-Cookie", self.build_guest_cookie("", max_age=0)),
                ],
            )
            return

        if parsed.path == "/api/backup/save":
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            db_file = BACKUP_DIR / f"vintage-cafe-{stamp}.db"
            json_file = BACKUP_DIR / f"vintage-cafe-{stamp}.json"
            write_sqlite_snapshot(db_file)
            with get_connection() as conn:
                bundle = build_full_export(conn)
            json_file.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
            self.send_json(
                HTTPStatus.CREATED,
                {
                    "saved": {
                        "dbFile": db_file.name,
                        "jsonFile": json_file.name,
                        "counts": bundle["counts"],
                        "exportedAt": bundle["exportedAt"],
                    }
                },
            )
            return

        if parsed.path == "/api/backup/restore":
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            fname = str(payload.get("file", "")).strip()
            if not re.fullmatch(r"vintage-cafe-\d{8}-\d{6}\.json", fname):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Select a valid .json backup file to restore."})
                return
            target = BACKUP_DIR / fname
            if not target.is_file():
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Backup file not found."})
                return
            try:
                bundle = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Backup file is unreadable."})
                return
            res_list = bundle.get("reservations")
            ord_list = bundle.get("orders")
            if not isinstance(res_list, list) or not isinstance(ord_list, list):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Backup file does not contain valid tables."})
                return

            with get_connection() as conn:
                conn.execute("DELETE FROM reservations")
                for r in res_list:
                    conn.execute(
                        """
                        INSERT INTO reservations (
                            ref_code, guests, party_count, res_date, res_time,
                            name, phone, notes, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(r["ref"]),
                            str(r["guests"]),
                            int(r.get("partyCount", 2)),
                            str(r["date"]),
                            str(r["time"]),
                            str(r["name"]),
                            str(r["phone"]),
                            str(r.get("notes", "")),
                            str(r.get("status", "confirmed")),
                            str(r.get("createdAt", datetime.now(timezone.utc).isoformat())),
                            str(r.get("updatedAt", datetime.now(timezone.utc).isoformat())),
                        ),
                    )
                conn.execute("DELETE FROM orders")
                for o in ord_list:
                    conn.execute(
                        """
                        INSERT INTO orders (
                            order_ref, customer_name, phone, order_type, table_label,
                            items_text, total_amount, notes, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(o["ref"]),
                            str(o["customerName"]),
                            str(o.get("phone", "")),
                            str(o.get("orderType", "Dine-in")),
                            str(o.get("tableLabel", "")),
                            str(o["items"]),
                            float(o.get("totalAmount", 0)),
                            str(o.get("notes", "")),
                            str(o.get("status", "pending")),
                            str(o.get("createdAt", datetime.now(timezone.utc).isoformat())),
                            str(o.get("updatedAt", datetime.now(timezone.utc).isoformat())),
                        ),
                    )
                menu_list = bundle.get("menuItems")
                if isinstance(menu_list, list):
                    conn.execute("DELETE FROM menu_items")
                    for idx, m in enumerate(menu_list):
                        conn.execute(
                            """
                            INSERT INTO menu_items (
                                item_ref, name, category, tag, description, price_label,
                                image_url, available, sort_order, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                str(m["ref"]),
                                str(m["name"]),
                                str(m.get("category", "plates")),
                                str(m.get("tag", "")),
                                str(m.get("description", "")),
                                str(m.get("priceLabel", "Pricing in-cafe")),
                                str(m.get("imageUrl", "")),
                                1 if m.get("available", True) else 0,
                                int(m.get("sortOrder", idx)),
                                str(m.get("createdAt", datetime.now(timezone.utc).isoformat())),
                                str(m.get("updatedAt", datetime.now(timezone.utc).isoformat())),
                            ),
                        )
            self.send_json(
                HTTPStatus.OK,
                {
                    "restored": fname,
                    "counts": {
                        "reservations": len(res_list),
                        "orders": len(ord_list),
                        "menuItems": len(menu_list) if isinstance(bundle.get("menuItems"), list) else None,
                    },
                },
            )
            return

        if parsed.path == "/api/menu":
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            cleaned, errors = validate_menu_payload(payload, require_all=True)
            if errors:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please review the highlighted fields.", "errors": errors},
                )
                return
            now_iso = datetime.now(timezone.utc).isoformat()
            with get_connection() as conn:
                item_ref = generate_menu_ref(conn)
                next_order = conn.execute("SELECT COALESCE(MAX(sort_order), -1) + 1 FROM menu_items").fetchone()[0]
                conn.execute(
                    """
                    INSERT INTO menu_items (
                        item_ref, name, category, tag, description, price_label,
                        image_url, available, sort_order, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item_ref,
                        cleaned["name"],
                        cleaned["category"],
                        cleaned["tag"],
                        cleaned["description"],
                        cleaned["price_label"],
                        cleaned["image_url"],
                        cleaned["available"],
                        int(next_order),
                        now_iso,
                        now_iso,
                    ),
                )
                row = conn.execute("SELECT * FROM menu_items WHERE item_ref = ?", (item_ref,)).fetchone()
            self.send_json(HTTPStatus.CREATED, {"item": serialize_menu_item(row)})
            return

        if parsed.path == "/api/orders":
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            cleaned, errors = validate_order_payload(payload, require_all=True)
            if errors:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please review the highlighted fields.", "errors": errors},
                )
                return
            now_iso = datetime.now(timezone.utc).isoformat()
            with get_connection() as conn:
                order_ref = generate_order_ref(conn)
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_ref, customer_name, phone, order_type, table_label,
                        items_text, total_amount, notes, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """,
                    (
                        order_ref,
                        cleaned["customer_name"],
                        cleaned["phone"],
                        cleaned["order_type"],
                        cleaned["table_label"],
                        cleaned["items_text"],
                        cleaned["total_amount"],
                        cleaned["notes"],
                        now_iso,
                        now_iso,
                    ),
                )
                row = conn.execute("SELECT * FROM orders WHERE order_ref = ?", (order_ref,)).fetchone()
            self.send_json(HTTPStatus.CREATED, {"order": serialize_order(row)})
            return

        if parsed.path != "/api/reservations":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
            return

        payload = self.read_json_body()
        if payload is None:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
            return

        cleaned, errors = validate_payload(payload, require_all=True)
        if errors:
            self.send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Please review the highlighted fields.", "errors": errors},
            )
            return

        now_iso = datetime.now(timezone.utc).isoformat()
        with get_connection() as conn:
            booked = conn.execute(
                """
                SELECT COUNT(*) FROM reservations
                WHERE res_date = ? AND res_time = ? AND status IN ('confirmed', 'seated')
                """,
                (cleaned["res_date"], cleaned["res_time"]),
            ).fetchone()[0]
            if booked >= SLOT_CAPACITY_TABLES:
                self.send_json(
                    HTTPStatus.CONFLICT,
                    {
                        "error": "That time slot is currently full. Please select another time.",
                        "errors": {"time": "That time slot is full. Please choose another."},
                    },
                )
                return

            ref_code = generate_ref_code(conn)
            conn.execute(
                """
                INSERT INTO reservations (
                    ref_code, guests, party_count, res_date, res_time,
                    name, phone, notes, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?)
                """,
                (
                    ref_code,
                    cleaned["guests"],
                    cleaned["party_count"],
                    cleaned["res_date"],
                    cleaned["res_time"],
                    cleaned["name"],
                    cleaned["phone"],
                    cleaned["notes"],
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute(
                "SELECT * FROM reservations WHERE ref_code = ?", (ref_code,)
            ).fetchone()

        self.send_json(HTTPStatus.CREATED, {"reservation": serialize_reservation(row)})

    def do_PATCH(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/menu/"):
            ref = parsed.path.removeprefix("/api/menu/").strip().upper()
            if not re.fullmatch(r"MNU-[A-Z0-9]{4,8}", ref):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid menu item reference."})
                return
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            with get_connection() as conn:
                existing = conn.execute("SELECT * FROM menu_items WHERE item_ref = ?", (ref,)).fetchone()
                if not existing:
                    self.send_json(HTTPStatus.NOT_FOUND, {"error": "Menu item not found."})
                    return
                cleaned, errors = validate_menu_payload(payload, require_all=False)
                if errors:
                    self.send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Please review the highlighted fields.", "errors": errors},
                    )
                    return
                now_iso = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """
                    UPDATE menu_items
                    SET name = ?, category = ?, tag = ?, description = ?,
                        price_label = ?, image_url = ?, available = ?, updated_at = ?
                    WHERE item_ref = ?
                    """,
                    (
                        cleaned.get("name", existing["name"]),
                        cleaned.get("category", existing["category"]),
                        cleaned.get("tag", existing["tag"]),
                        cleaned.get("description", existing["description"]),
                        cleaned.get("price_label", existing["price_label"]),
                        cleaned.get("image_url", existing["image_url"]),
                        cleaned.get("available", existing["available"]),
                        now_iso,
                        ref,
                    ),
                )
                updated = conn.execute("SELECT * FROM menu_items WHERE item_ref = ?", (ref,)).fetchone()
            self.send_json(HTTPStatus.OK, {"item": serialize_menu_item(updated)})
            return

        if parsed.path.startswith("/api/orders/"):
            ref = parsed.path.removeprefix("/api/orders/").strip().upper()
            if not re.fullmatch(r"ORD-[A-Z0-9]{4,8}", ref):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid order reference."})
                return
            payload = self.read_json_body()
            if payload is None:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
                return
            with get_connection() as conn:
                existing = conn.execute("SELECT * FROM orders WHERE order_ref = ?", (ref,)).fetchone()
                if not existing:
                    self.send_json(HTTPStatus.NOT_FOUND, {"error": "Order not found."})
                    return
                req_status = payload.get("status")
                if req_status is not None:
                    req_status = str(req_status).strip().lower()
                    if req_status not in ALLOWED_ORDER_STATUSES:
                        self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid order status."})
                        return
                cleaned, errors = validate_order_payload(payload, require_all=False)
                if errors:
                    self.send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "Please review the highlighted fields.", "errors": errors},
                    )
                    return
                now_iso = datetime.now(timezone.utc).isoformat()
                conn.execute(
                    """
                    UPDATE orders
                    SET customer_name = ?, phone = ?, order_type = ?, table_label = ?,
                        items_text = ?, total_amount = ?, notes = ?, status = ?, updated_at = ?
                    WHERE order_ref = ?
                    """,
                    (
                        cleaned.get("customer_name", existing["customer_name"]),
                        cleaned.get("phone", existing["phone"]),
                        cleaned.get("order_type", existing["order_type"]),
                        cleaned.get("table_label", existing["table_label"]),
                        cleaned.get("items_text", existing["items_text"]),
                        cleaned.get("total_amount", existing["total_amount"]),
                        cleaned.get("notes", existing["notes"]),
                        req_status or existing["status"],
                        now_iso,
                        ref,
                    ),
                )
                updated = conn.execute("SELECT * FROM orders WHERE order_ref = ?", (ref,)).fetchone()
            self.send_json(HTTPStatus.OK, {"order": serialize_order(updated)})
            return

        if not parsed.path.startswith("/api/reservations/"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
            return

        ref = parsed.path.removeprefix("/api/reservations/").strip().upper()
        if not re.fullmatch(r"VC-[A-Z0-9]{4,8}", ref):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid reservation reference."})
            return

        payload = self.read_json_body()
        if payload is None:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON request body."})
            return

        with get_connection() as conn:
            existing = conn.execute(
                "SELECT * FROM reservations WHERE ref_code = ?", (ref,)
            ).fetchone()
            if not existing:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Reservation not found."})
                return

            now_iso = datetime.now(timezone.utc).isoformat()
            req_status = payload.get("status")
            if req_status is not None:
                req_status = str(req_status).strip().lower()
                if req_status not in ALLOWED_STATUSES:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid reservation status."})
                    return

            cleaned, errors = validate_payload(payload, require_all=False)
            if errors:
                self.send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Please review the highlighted fields.", "errors": errors},
                )
                return

            next_date = cleaned.get("res_date", existing["res_date"])
            next_time = cleaned.get("res_time", existing["res_time"])
            next_status = req_status or ("confirmed" if cleaned else existing["status"])

            if next_status in ("confirmed", "seated") and (
                next_date != existing["res_date"]
                or next_time != existing["res_time"]
                or existing["status"] not in ("confirmed", "seated")
            ):
                booked = conn.execute(
                    """
                    SELECT COUNT(*) FROM reservations
                    WHERE res_date = ? AND res_time = ? AND status IN ('confirmed', 'seated') AND ref_code != ?
                    """,
                    (next_date, next_time, ref),
                ).fetchone()[0]
                if booked >= SLOT_CAPACITY_TABLES:
                    self.send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "error": "That time slot is currently full. Please select another time.",
                            "errors": {"time": "That time slot is full. Please choose another."},
                        },
                    )
                    return

            conn.execute(
                """
                UPDATE reservations
                SET guests = ?, party_count = ?, res_date = ?, res_time = ?,
                    name = ?, phone = ?, notes = ?, status = ?, updated_at = ?
                WHERE ref_code = ?
                """,
                (
                    cleaned.get("guests", existing["guests"]),
                    cleaned.get("party_count", existing["party_count"]),
                    next_date,
                    next_time,
                    cleaned.get("name", existing["name"]),
                    cleaned.get("phone", existing["phone"]),
                    cleaned.get("notes", existing["notes"]),
                    next_status,
                    now_iso,
                    ref,
                ),
            )
            updated = conn.execute(
                "SELECT * FROM reservations WHERE ref_code = ?", (ref,)
            ).fetchone()

        self.send_json(HTTPStatus.OK, {"reservation": serialize_reservation(updated)})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/menu/"):
            ref = parsed.path.removeprefix("/api/menu/").strip().upper()
            if not re.fullmatch(r"MNU-[A-Z0-9]{4,8}", ref):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid menu item reference."})
                return
            with get_connection() as conn:
                cur = conn.execute("DELETE FROM menu_items WHERE item_ref = ?", (ref,))
                if cur.rowcount == 0:
                    self.send_json(HTTPStatus.NOT_FOUND, {"error": "Menu item not found."})
                    return
            self.send_json(HTTPStatus.OK, {"deleted": ref})
            return

        if parsed.path.startswith("/api/orders/"):
            ref = parsed.path.removeprefix("/api/orders/").strip().upper()
            if not re.fullmatch(r"ORD-[A-Z0-9]{4,8}", ref):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid order reference."})
                return
            with get_connection() as conn:
                cur = conn.execute("DELETE FROM orders WHERE order_ref = ?", (ref,))
                if cur.rowcount == 0:
                    self.send_json(HTTPStatus.NOT_FOUND, {"error": "Order not found."})
                    return
            self.send_json(HTTPStatus.OK, {"deleted": ref})
            return

        if not parsed.path.startswith("/api/reservations/"):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
            return

        ref = parsed.path.removeprefix("/api/reservations/").strip().upper()
        if not re.fullmatch(r"VC-[A-Z0-9]{4,8}", ref):
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid reservation reference."})
            return

        with get_connection() as conn:
            cur = conn.execute("DELETE FROM reservations WHERE ref_code = ?", (ref,))
            if cur.rowcount == 0:
                self.send_json(HTTPStatus.NOT_FOUND, {"error": "Reservation not found."})
                return

        self.send_json(HTTPStatus.OK, {"deleted": ref})


def run() -> None:
    """Initialize SQLite storage and run the threaded HTTP server."""
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), CafeRequestHandler)
    print(f"Vintage Cafe server listening on http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    run()
