# Device Dump Workflow - Quick Test

## Step 1: Capture Device Dump (While Connected)

```bash
cd biometric_connector
python run.py dump
```

Expected output:
```
Capturing device data from 192.168.1.190:4370...
Fetched 5 users from device
Fetched 19254 unique attendance records from device
✓ Device data captured: device_dumps/dump_20260601_154243.json
  Users: 5, Entries: 19254
```

This creates two files:
- `device_dumps/latest_dump.json` - Always the latest capture
- `device_dumps/dump_20260601_154243.json` - Timestamped backup

## Step 2: Verify JSON File

```bash
ls -lh device_dumps/
```

You should see:
```
-rw-r--r-- ... latest_dump.json              (~3.5 MB for 19k entries)
-rw-r--r-- ... dump_20260601_154243.json     (~3.5 MB)
```

Check the structure:
```bash
head -50 device_dumps/latest_dump.json
```

Should show:
```json
{
  "metadata": {
    "device_ip": "192.168.1.190",
    "device_port": 4370,
    "captured_at": "2026-06-01T15:42:43.123456",
    "user_count": 5,
    "entry_count": 19254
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

## Step 3: Use Dump in DEV_MODE (Offline)

```bash
DEV_MODE=true python run.py start
```

Expected output:
```
🔧 DEV_MODE enabled — using mock device data
🔄 Loaded 5 users from device dump
🔄 Loaded 19254 entries from device dump (showing last 50)
```

Then:
- Navigate to http://localhost:5000
- Dashboard shows dev mode banner
- Click "View Entries" - shows REAL data from your device
- All features work with captured data

## Step 4: Verify It Works

```bash
curl http://localhost:5000/api/stats -H "Cookie: session=YOUR_SESSION"
```

Should show stats from the dump data:
```json
{
  "total": 19254,
  "synced": 0,
  "pending": 19254,
  "dead_letter": 0
}
```

## What's Happening

### Real Device (Normal Mode)
```
Your Device (192.168.1.190:4370)
        ↓
   pyzk library
        ↓
  fetch_device_users()
  fetch_device_entries()
        ↓
   Live data
```

### Dev Mode with Dump
```
device_dumps/latest_dump.json
        ↓
  load_device_dump()
        ↓
  mock_fetch_users()
  mock_fetch_entries()
        ↓
  Captured data (19k entries, real format)
```

## Benefits

✅ **Same format** as real device data  
✅ **Real entries** captured from your device  
✅ **19k+ records** for testing  
✅ **No network needed** when using dump  
✅ **Reproducible** - same data every time  
✅ **Git-friendly** - can commit dumps  
✅ **Fast development** - instant data  

## Managing Multiple Dumps

```bash
# List all dumps
python run.py dump --list

# Capture with custom name
python run.py dump --name=friday_afternoon

# Creates: device_dumps/dump_friday_afternoon.json
```

To use a specific dump instead of latest, you'd modify the code to load it.

## Troubleshooting

| Issue | Solution |
|-------|----------|
| DEV_MODE not using dump | Verify file exists: `ls -la device_dumps/latest_dump.json` |
| Dump file is empty | Device might not have entries; try capturing again |
| Can't capture dump | Device is unreachable; try `ping 192.168.1.190` |
| DEV_MODE still connects to device | Check: `echo $DEV_MODE` - should be "true" |

## Notes

- Dumps are saved in **device_dumps/** directory (auto-created)
- **latest_dump.json** is always overwritten with newest capture
- Timestamped dumps are kept for historical reference
- JSON format includes full datetime in ISO 8601 format
- All ~19k entries are captured in one connection (no pagination needed)
