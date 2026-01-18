import os
import time
from datetime import datetime
from flask import Flask, request, jsonify
from supabase import create_client, Client
import threading
from flask_cors import CORS

app = Flask(__name__)
CORS(app) # Enable CORS for all routes

# --- Supabase Configuration ---
# REPLACE with your actual Supabase URL and Key
SUPABASE_URL = "https://kumriwghocjveagqgxin.supabase.co"
SUPABASE_KEY = "sb_publishable_feJQrFNMlAbX3RvGNnxg4Q_dipf0N4k"

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

# --- State tracking ---
active_agents = {} # { agent_id: { last_seen, hostname, session_id } }

def check_offline_agents():
    """Background monitoring to detect disconnected PCs"""
    while True:
        now = time.time()
        offline_ids = []
        for aid, data in active_agents.items():
            if now - data['last_seen'] > 35: # 35s timeout
                offline_ids.append(aid)
        
        for aid in offline_ids:
            data = active_agents[aid]
            end_time = datetime.now().isoformat()
            
            # 1. Update live_status to offline
            supabase.table("live_status").update({
                "status": "offline",
                "cpu_usage": 0,
                "last_seen": end_time
            }).eq("agent_id", aid).execute()

            # 2. Close the Session in history
            if data.get('session_id'):
                supabase.table("sessions").update({
                    "end_time": end_time,
                    "is_active": False
                }).eq("id", data['session_id']).execute()

            print(f"[-] PC OFFLINE: {data['hostname']} ({aid})")
            del active_agents[aid]
            
        time.sleep(10)

@app.route('/register', methods=['POST'])
def register_agent():
    """Initial registration of Agent (City, Lab, Hostname)"""
    data = request.json
    aid = data.get('agent_id')
    
    supabase.table("agents").upsert({
        "agent_id": aid,
        "hostname": data.get('hostname'),
        "city": data.get('city'),
        "lab": data.get('lab'),
        "updated_at": datetime.now().isoformat()
    }, on_conflict="agent_id").execute()
    
    return jsonify({"status": "registered"}), 200

@app.route('/heartbeat', methods=['POST'])
def heartbeat():
    """Live tracking and Session management Balance"""
    data = request.json
    aid = data.get('agent_id')
    hostname = data.get('hostname')
    cpu = data.get('cpu_usage')
    score = data.get('score')
    city = data.get('city')
    lab = data.get('lab')
    now_iso = datetime.now().isoformat()

    if aid not in active_agents:
        # PC just came ONLINE - Ensure agent exists in master table first (FK)
        try:
            supabase.table("agents").upsert({
                "agent_id": aid,
                "hostname": hostname,
                "city": city,
                "lab": lab,
                "updated_at": now_iso
            }, on_conflict="agent_id").execute()
        except Exception as e:
            print(f"Agent Upsert Error: {e}")

        # --- SESSION CLEANUP ---
        # Close any old "Zombie" sessions for this PC that didn't close properly
        try:
            supabase.table("sessions").update({
                "end_time": now_iso,
                "is_active": False
            }).eq("agent_id", aid).eq("is_active", True).execute()
        except: pass

        # Start new Session
        try:
            session_res = supabase.table("sessions").insert({
                "agent_id": aid,
                "start_time": now_iso,
                "is_active": True
            }).execute()
            session_id = session_res.data[0]['id'] if session_res.data else None
        except Exception as e:
            print(f"Session Insert Error: {e}")
            session_id = None
        
        active_agents[aid] = {
            "last_seen": time.time(),
            "hostname": hostname,
            "session_id": session_id
        }
        
        # Update Live Dashboard
        try:
            supabase.table("live_status").upsert({
                "agent_id": aid,
                "hostname": hostname,
                "status": "online",
                "cpu_usage": cpu,
                "current_score": score,
                "session_start": now_iso,
                "last_seen": now_iso
            }, on_conflict="agent_id").execute()
        except Exception as e:
            print(f"Supabase Live Update Error: {e}")
        print(f"[+] PC ONLINE: {hostname} ({aid})")
    else:
        # Update existing Online PC
        active_agents[aid]['last_seen'] = time.time()
        
        supabase.table("live_status").upsert({
            "agent_id": aid,
            "hostname": hostname,
            "cpu_usage": cpu,
            "current_score": score,
            "last_seen": now_iso,
            "status": "online"
        }, on_conflict="agent_id").execute()
        
        # Update current session score
        if active_agents[aid]['session_id']:
            supabase.table("sessions").update({
                "total_score": score,
                "last_update": now_iso
            }).eq("id", active_agents[aid]['session_id']).execute()
            
        # Update Agent Master Data if changed (Atomic Update)
        try:
            supabase.table("agents").upsert({
                "agent_id": aid,
                "hostname": hostname,
                "city": city,
                "lab": lab,
                "updated_at": now_iso
            }, on_conflict="agent_id").execute()
        except Exception as e:
            print(f"Agent Update Error: {e}")

        print(f"[*] Heartbeat from {hostname} in {city} (ID: {aid})")

    return jsonify({"status": "ok"}), 200

@app.route('/daily_report', methods=['POST'])
def daily_report():
    """Recording complete daily totals"""
    data = request.json
    supabase.table("daily_logs").insert({
        "agent_id": data.get('agent_id'),
        "log_date": data.get('date'),
        "total_score": data.get('total_score'),
        "hostname": data.get('hostname')
    }).execute()
    return jsonify({"status": "daily_logged"}), 200

@app.route('/', defaults={'path': ''})
@app.route('/<path:path>', methods=['GET', 'POST', 'PUT', 'DELETE'])
def catch_all(path):
    print(f"DEBUG: Received request to /{path} [{request.method}]")
    return jsonify({"error": "Path not found"}), 404

# Start the offline checker thread (Runs in background even on cloud/Gunicorn)
threading.Thread(target=check_offline_agents, daemon=True).start()

if __name__ == "__main__":
    
    # Get port from environment variable (default to 5050 for local testing)
    port = int(os.environ.get("PORT", 5050))
    
    print(f"Server starting on port {port}...")
    # host='0.0.0.0' is required for Render/Cloud deployment
    app.run(host='0.0.0.0', port=port)
