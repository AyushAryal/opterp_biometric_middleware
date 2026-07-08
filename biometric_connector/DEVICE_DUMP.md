# Device Dump & Offline Mode Guide

## Overview

The **Device Dump** feature allows you to capture real biometric device data and save it as a JSON file. This enables you to:

- **Develop offline** without needing the physical device
- **Test with real data** instead of generated mock data
- **Work from anywhere** using previously captured data
- **Debug issues** using real attendance records from the device

## Quick Start

### 1. Capture Device Data (From Your Device)

When you have access to the biometric device:

```bash
cd biometric_connector
python run.py dump
```

This will:
- Connect to your device (using config IP/port)
- Fetch all users and attendance entries
- Save as `device_dumps/latest_dump.json`
- Display captured user/entry counts

### 2. Use Dump in Dev Mode

When you DON'T have device access:

```bash
# Start in dev mode - automatically loads latest dump
DEV_MODE=true python run.py start
```

The system will:
- Check if `device_dumps/latest_dump.json` exists
- Load real data from the dump
- Show "🔄 Loaded X users from device dump" in logs
- Use exact data captured from your device

### 3. Test Everything Offline

Your entire workflow now works without the device:
- Browse real attendance entries
- View real users from your device
- Test sync with real data
- No network calls to device needed

## CLI Commands

### Capture a Dump

```bash
# Basic - saves as latest_dump.json
python run.py dump

# With custom name
python run.py dump --name=friday_morning
# Saves as: device_dumps/dump_friday_morning.json

# List all dumps
python run.py dump --list
```

## Web API Endpoints

### Capture Dump via API

```bash
curl -X POST http://localhost:5000/api/dump/capture \
  -H "Content-Type: application/json" \
  -d '{"session": "..."}' \
  --cookie "session=YOUR_SESSION_ID"
```

Response:
```json
{
  "ok": true,
  "message": "Device dump captured successfully",
  "dump": {
    "device_ip": "192.168.1.100",
    "device_port": 4370,
    "captured_at": "2026-06-01T15:30:00",
    "user_count": 5,
    "entry_count": 243
  }
}
```

### List Available Dumps

```bash
curl http://localhost:5000/api/dump/list \
  --cookie "session=YOUR_SESSION_ID"
```

Response:
```json
{
  "ok": true,
  "dumps": [
    {
      "filename": "dump_friday_afternoon",
      "path": "/path/to/dump_friday_afternoon.json",
      "device_ip": "192.168.1.100",
      "captured_at": "2026-06-01T15:30:00",
      "user_count": 5,
      "entry_count": 243
    }
  ]
}
```

## How It Works

### Data Flow

```
┌─────────────────┐
│  Real Device    │
└────────┬────────┘
         │
    dump command
    fetch_device_users()
    fetch_device_entries()
         │
         ▼
┌──────────────────────────────────┐
│  device_dumps/latest_dump.json   │
│  ├── metadata                    │
│  │   ├── device_ip              │
│  │   ├── captured_at            │
│  │   ├── user_count             │
│  │   └── entry_count            │
│  ├── users[]                     │
│  │   ├── uid, name, privilege   │
│  │   └── group_id               │
│  └── entries[]                   │
│      ├── device_uid, punch_time │
│      ├── punch_type, raw_status │
│      └── ...                     │
└──────────────┬───────────────────┘
               │
        DEV_MODE=true
               │
         ▼─────────────┬────┬──────
         │             │    │
    mock_device.py  checks DEV_MODE
    _load_dump_if_available()
         │
         ▼
    Returns REAL device data
    (not generated)
         │
         ▼
    Web UI, Sync, etc.
    All work identically
```

## Directory Structure

```
biometric_connector/
├── device_dumps/
│   ├── latest_dump.json           # Automatically created by dump command
│   ├── dump_friday_morning.json   # Named dumps
│   ├── dump_friday_afternoon.json
│   └── ...
├── connector/
│   ├── device_dump.py             # Dump capture/load logic
│   ├── mock_device.py             # Mock data provider (updated)
│   ├── device.py                  # Device module (updated)
│   └── ...
└── ...
```

## Typical Workflow

### Development Workflow

```bash
# Day 1: Access device
# ─────────────────────
$ cd biometric_connector
$ python run.py dump
✅ Device dump saved successfully!
   Users captured: 5
   Entries captured: 243

# Save to git
$ git add device_dumps/
$ git commit -m "Add device dump from 2026-06-01"

# Days 2-N: Work offline anywhere
# ──────────────────────────────────
$ DEV_MODE=true python run.py start

# Logs show:
# 🔄 Loaded 5 users from device dump
# 🔄 Loaded 243 entries from device dump (showing last 50)

# Everything works with REAL data!
```

### Production Setup

```bash
# Production: Real device always
# ──────────────────────────────
$ unset DEV_MODE
$ python run.py start

# Logs show:
# Connected to device 192.168.1.100:4370 (attempt 1)
# Fetched 5 users from device 192.168.1.100
# Fetched 243 attendance records from device 192.168.1.100
```

## Data Format

### Dump JSON Structure

```json
{
  "metadata": {
    "device_ip": "192.168.1.100",
    "device_port": 4370,
    "captured_at": "2026-06-01T15:30:45.123456",
    "user_count": 5,
    "entry_count": 243
  },
  "users": [
    {
      "uid": "1",
      "name": "John Doe",
      "privilege": 0,
      "group_id": 1
    },
    ...
  ],
  "entries": [
    {
      "device_uid": "1",
      "punch_time": "2026-06-01T08:30:00+00:00",
      "punch_type": "IN",
      "raw_status": 0
    },
    ...
  ]
}
```

## Features

✅ **Real Device Data** - Exact data from your device  
✅ **Offline Development** - Work anywhere without device  
✅ **Multiple Dumps** - Capture at different times  
✅ **Automatic Fallback** - Uses generated data if no dump  
✅ **Full Integration** - Works transparently with all features  
✅ **Web API Support** - Capture dumps from dashboard  
✅ **Version Control** - Dumps can be committed to git  

## Pro Tips

1. **Before major work**: Capture a fresh dump
   ```bash
   python run.py dump --name=baseline
   ```

2. **Compare data over time**: Capture daily
   ```bash
   python run.py dump --name=$(date +%Y-%m-%d_%H:%M)
   ```

3. **Use with git**: Track changes in device data
   ```bash
   git add device_dumps/
   git commit -m "Update device dumps after sync"
   ```

4. **Check what you have**: List available dumps
   ```bash
   python run.py dump --list
   ```

## Troubleshooting

| Issue | Solution |
|-------|----------|
| "Device not found" when dumping | Ensure device IP/port in config is correct |
| Dump is old | Capture a new dump: `python run.py dump` |
| DEV_MODE not using dump | Check: `ls -la device_dumps/latest_dump.json` |
| Want different dump loaded | Use custom names and update logic |
| Dump file is huge | Entries are detailed - this is normal (~100KB per 1000 entries) |

## Scenarios

### Scenario 1: Travel
```bash
# Before trip: Capture dump at office
python run.py dump --name=office_2026-06-01

# While traveling
DEV_MODE=true python run.py start
# Use office data for development

# Back at office: Capture fresh dump
python run.py dump
```

### Scenario 2: Testing
```bash
# Test with real data from Monday
python run.py dump --name=monday_real_data

# Work on features using Monday's exact data
DEV_MODE=true python run.py start

# Verify against Monday data
# Make changes

# Test with current data
python run.py dump
DEV_MODE=true python run.py start
```

### Scenario 3: CI/CD
```bash
# Production: Real device
docker run --env DEV_MODE=false my-app

# Testing: Real data dumps in image
docker run --env DEV_MODE=true my-app
```

## Files Involved

- **`connector/device_dump.py`** (NEW) - Dump capture/load logic
- **`connector/mock_device.py`** (MODIFIED) - Loads dumps if available
- **`connector/device.py`** (MODIFIED) - Routes to appropriate source
- **`connector/cli.py`** (MODIFIED) - Added `dump` command
- **`connector/web/routes.py`** (MODIFIED) - Added API endpoints
