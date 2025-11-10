import os
import sys
import argparse
import logging
import random
import socket
from pathlib import Path
from flask import Flask, jsonify, send_from_directory, request, abort
from functools import wraps

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s"
)
logger = logging.getLogger("carpool_app")

app = Flask(__name__)

# Security: Set secret key from environment or generate fallback (not recommended for production)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or os.urandom(32)

# OAuth 2.0 configuration (example placeholders, must be set in environment)
OAUTH_CLIENT_ID = os.environ.get("OAUTH_CLIENT_ID")
OAUTH_CLIENT_SECRET = os.environ.get("OAUTH_CLIENT_SECRET")
OAUTH_AUTHORIZATION_URL = os.environ.get("OAUTH_AUTHORIZATION_URL")
OAUTH_TOKEN_URL = os.environ.get("OAUTH_TOKEN_URL")
OAUTH_REDIRECT_URI = os.environ.get("OAUTH_REDIRECT_URI")

if not all([OAUTH_CLIENT_ID, OAUTH_CLIENT_SECRET, OAUTH_AUTHORIZATION_URL, OAUTH_TOKEN_URL, OAUTH_REDIRECT_URI]):
    logger.warning("OAuth 2.0 environment variables are not fully set. Authentication routes may fail.")

# Utility: Find a free port if needed
def find_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]

# Middleware: Simple request logging
@app.before_request
def log_request_info():
    logger.info(f"{request.method} {request.path} from {request.remote_addr}")

# Middleware: Basic error handler for JSON responses
@app.errorhandler(Exception)
def handle_exception(e):
    code = 500
    if hasattr(e, "code") and isinstance(e.code, int):
        code = e.code
    logger.error(f"Error handling request: {e}", exc_info=True)
    response = {"error": str(e)}
    return jsonify(response), code

# OAuth 2.0 token required decorator (simplified)
def token_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return jsonify({"error": "Authorization header missing or invalid"}), 401
        token = auth_header[len("Bearer "):].strip()
        # Here, validate token properly (e.g., introspection or JWT verification)
        # For demonstration, reject empty tokens
        if not token:
            return jsonify({"error": "Invalid token"}), 401
        # TODO: Implement real token validation logic
        return f(*args, **kwargs)
    return decorated

# Serve smoke-test HTML at root
@app.route("/")
def index():
    base_path = Path(__file__).resolve().parent
    try:
        return send_from_directory(base_path, "test_index.html")
    except Exception as e:
        logger.error(f"Failed to serve test_index.html: {e}")
        abort(404)

# Health check endpoint
@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})

# User management blueprint (simplified inline for this module)
from flask import Blueprint

user_bp = Blueprint("user", __name__, url_prefix="/api/users")

# In-memory user store for demonstration (replace with DB in production)
_users = {}
_user_id_seq = 1

@user_bp.route("/", methods=["POST"])
def register_user():
    global _user_id_seq
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Missing JSON body"}), 400
    username = data.get("username")
    email = data.get("email")
    role = data.get("role", "passenger")
    if not username or not email:
        return jsonify({"error": "username and email are required"}), 400
    # Check for duplicates
    if any(u["email"] == email for u in _users.values()):
        return jsonify({"error": "Email already registered"}), 409
    user_id = _user_id_seq
    _user_id_seq += 1
    user = {
        "id": user_id,
        "username": username,
        "email": email,
        "role": role,
        "rating": None,
        "reviews": []
    }
    _users[user_id] = user
    logger.info(f"Registered new user: {username} ({email}) with id {user_id}")
    return jsonify(user), 201

@user_bp.route("/<int:user_id>", methods=["GET"])
@token_required
def get_user(user_id):
    user = _users.get(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    return jsonify(user)

@user_bp.route("/<int:user_id>", methods=["PUT"])
@token_required
def update_user(user_id):
    user = _users.get(user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Missing JSON body"}), 400
    # Allow updating username and role only for demo
    username = data.get("username")
    role = data.get("role")
    if username:
        user["username"] = username
    if role in ("driver", "passenger"):
        user["role"] = role
    logger.info(f"Updated user {user_id}")
    return jsonify(user)

app.register_blueprint(user_bp)

# Ride management blueprint
ride_bp = Blueprint("ride", __name__, url_prefix="/api/rides")

_rides = {}
_ride_id_seq = 1

@ride_bp.route("/", methods=["POST"])
@token_required
def create_ride():
    global _ride_id_seq
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Missing JSON body"}), 400
    required_fields = ["driver_id", "origin", "destination", "date", "time", "available_seats", "price_per_seat"]
    missing = [f for f in required_fields if f not in data]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400
    driver_id = data["driver_id"]
    if driver_id not in _users or _users[driver_id]["role"] != "driver":
        return jsonify({"error": "Invalid driver_id or user is not a driver"}), 400
    ride_id = _ride_id_seq
    _ride_id_seq += 1
    ride = {
        "id": ride_id,
        "driver_id": driver_id,
        "origin": data["origin"],
        "destination": data["destination"],
        "date": data["date"],
        "time": data["time"],
        "available_seats": data["available_seats"],
        "price_per_seat": data["price_per_seat"],
        "passengers": [],
        "status": "scheduled"
    }
    _rides[ride_id] = ride
    logger.info(f"Created ride {ride_id} by driver {driver_id}")
    return jsonify(ride), 201

@ride_bp.route("/search", methods=["GET"])
@token_required
def search_rides():
    origin = request.args.get("origin")
    destination = request.args.get("destination")
    date = request.args.get("date")
    if not origin or not destination or not date:
        return jsonify({"error": "origin, destination, and date query parameters are required"}), 400
    # Simple filter for demonstration
    matched = [
        r for r in _rides.values()
        if r["origin"].lower() == origin.lower()
        and r["destination"].lower() == destination.lower()
        and r["date"] == date
        and r["available_seats"] > 0
        and r["status"] == "scheduled"
    ]
    return jsonify(matched)

@ride_bp.route("/<int:ride_id>", methods=["GET"])
@token_required
def get_ride(ride_id):
    ride = _rides.get(ride_id)
    if not ride:
        return jsonify({"error": "Ride not found"}), 404
    return jsonify(ride)

@ride_bp.route("/<int:ride_id>/request", methods=["POST"])
@token_required
def request_ride(ride_id):
    ride = _rides.get(ride_id)
    if not ride:
        return jsonify({"error": "Ride not found"}), 404
    data = request.get_json(force=True, silent=True)
    if not data or "passenger_id" not in data:
        return jsonify({"error": "passenger_id is required"}), 400
    passenger_id = data["passenger_id"]
    if passenger_id not in _users or _users[passenger_id]["role"] != "passenger":
        return jsonify({"error": "Invalid passenger_id or user is not a passenger"}), 400
    if passenger_id in ride["passengers"]:
        return jsonify({"error": "Passenger already requested this ride"}), 409
    if ride["available_seats"] <= 0:
        return jsonify({"error": "No available seats"}), 409
    ride["passengers"].append(passenger_id)
    ride["available_seats"] -= 1
    logger.info(f"Passenger {passenger_id} requested ride {ride_id}")
    return jsonify(ride)

app.register_blueprint(ride_bp)

# Messaging blueprint
message_bp = Blueprint("message", __name__, url_prefix="/api/messages")

_messages = {}
_message_id_seq = 1

@message_bp.route("/", methods=["POST"])
@token_required
def send_message():
    global _message_id_seq
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Missing JSON body"}), 400
    required_fields = ["sender_id", "receiver_id", "ride_id", "content"]
    missing = [f for f in required_fields if f not in data]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400
    sender_id = data["sender_id"]
    receiver_id = data["receiver_id"]
    ride_id = data["ride_id"]
    if sender_id not in _users or receiver_id not in _users:
        return jsonify({"error": "Invalid sender_id or receiver_id"}), 400
    if ride_id not in _rides:
        return jsonify({"error": "Invalid ride_id"}), 400
    message_id = _message_id_seq
    _message_id_seq += 1
    message = {
        "id": message_id,
        "sender_id": sender_id,
        "receiver_id": receiver_id,
        "ride_id": ride_id,
        "content": data["content"],
        "timestamp": request.date if hasattr(request, "date") else None
    }
    _messages[message_id] = message
    logger.info(f"Message {message_id} sent from {sender_id} to {receiver_id} for ride {ride_id}")
    return jsonify(message), 201

@message_bp.route("/ride/<int:ride_id>", methods=["GET"])
@token_required
def get_messages_for_ride(ride_id):
    if ride_id not in _rides:
        return jsonify({"error": "Ride not found"}), 404
    ride_messages = [m for m in _messages.values() if m["ride_id"] == ride_id]
    return jsonify(ride_messages)

app.register_blueprint(message_bp)

# Payment blueprint (mock implementation)
payment_bp = Blueprint("payment", __name__, url_prefix="/api/payments")

_payments = {}
_payment_id_seq = 1

@payment_bp.route("/charge", methods=["POST"])
@token_required
def charge_payment():
    global _payment_id_seq
    data = request.get_json(force=True, silent=True)
    if not data:
        return jsonify({"error": "Missing JSON body"}), 400
    required_fields = ["user_id", "ride_id", "amount", "payment_method"]
    missing = [f for f in required_fields if f not in data]
    if missing:
        return jsonify({"error": f"Missing fields: {', '.join(missing)}"}), 400
    user_id = data["user_id"]
    ride_id = data["ride_id"]
    amount = data["amount"]
    payment_method = data["payment_method"]
    if user_id not in _users:
        return jsonify({"error": "Invalid user_id"}), 400
    if ride_id not in _rides:
        return jsonify({"error": "Invalid ride_id"}), 400
    # Here integrate with Stripe/PayPal SDKs using environment keys (not implemented)
    # For demo, simulate success
    payment_id = _payment_id_seq
    _payment_id_seq += 1
    payment_record = {
        "id": payment_id,
        "user_id": user_id,
        "ride_id": ride_id,
        "amount": amount,
        "payment_method": payment_method,
        "status": "succeeded"
    }
    _payments[payment_id] = payment_record
    logger.info(f"Processed payment {payment_id} for user {user_id} ride {ride_id} amount {amount}")
    return jsonify(payment_record), 201

app.register_blueprint(payment_bp)

# Mapping service integration placeholder (Google Maps API key from env)
GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY")

@app.route("/api/maps/route", methods=["GET"])
@token_required
def get_route():
    origin = request.args.get("origin")
    destination = request.args.get("destination")
    if not origin or not destination:
        return jsonify({"error": "origin and destination query parameters are required"}), 400
    if not GOOGLE_MAPS_API_KEY:
        return jsonify({"error": "Mapping service API key not configured"}), 503
    # For demonstration, return a mocked route summary
    route_info = {
        "origin": origin,
        "destination": destination,
        "distance_km": 12.5,
        "duration_min": 25,
        "polyline": "mocked_polyline_data"
    }
    return jsonify(route_info)

def parse_cli_args():
    parser = argparse.ArgumentParser(description="Carpool Flask Backend Server")
    parser.add_argument("--host", type=str, default="0.0.0.0", help="Host to listen on")
    parser.add_argument("--port", type=int, help="Port to listen on")
    args = parser.parse_args()
    return args.host, args.port

if __name__ == "__main__":
    host, port = parse_cli_args()
    if port is None:
        port_env = os.environ.get("PREVIEW_SERVER_PORT") or os.environ.get("PORT")
        if port_env and port_env.isdigit():
            port = int(port_env)
        else:
            port = find_free_port()
    logger.info(f"Starting server on {host}:{port}")
    app.run(host=host, port=port, debug=False)