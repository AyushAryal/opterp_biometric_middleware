# Frappe Employee Checkin Sync

Automatically sync biometric device attendance entries to Frappe Employee Checkin records.

## Overview

The system maps device user IDs to Frappe Employees using the `attendance_device_id` field, then creates Employee Checkin records for each punch (IN/OUT).

## Setup

### 1. Configure Employee Records

In Frappe, add device IDs to your Employee records:

1. Go to **HR Module → Employee**
2. Open an employee record
3. Find the field: **`attendance_device_id`** (text field)
4. Enter the user ID from your biometric device
5. Save

Example:
```
Employee: HR-EMP-00001
Name: John Doe
attendance_device_id: 1
```

### 2. Use Mapping API (Optional)

To set up mappings programmatically:

```bash
curl -X POST http://localhost:5000/api/sync/map-device \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION" \
  -d '{
    "device_id": "1",
    "employee_id": "HR-EMP-00001"
  }'
```

Response:
```json
{
  "ok": true,
  "message": "Device mapped to employee",
  "results": {
    "updated": 1,
    "errors": 0
  }
}
```

## Sync Process

### Check Unmapped Devices

Find device IDs that don't have employee mappings:

```bash
curl http://localhost:5000/api/sync/device-mapping \
  -H "Cookie: session=YOUR_SESSION"
```

Response:
```json
{
  "ok": true,
  "unmapped_count": 2,
  "unmapped_ids": ["7", "8"]
```

### Sync Entries (Dry Run)

Test the sync without creating records:

```bash
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION" \
  -d '{"dry_run": true}'
```

Response:
```json
{
  "ok": true,
  "message": "Sync completed",
  "dry_run": true,
  "results": {
    "total": 1000,
    "created": 850,
    "skipped": 140,
    "errors": 10,
    "errors_list": [...]
  }
}
```

### Sync Entries (Actual)

Create Employee Checkin records in Frappe:

```bash
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION"
```

This will:
1. Fetch last 1000 attendance records from device database
2. Look up employee for each device user ID
3. Check if checkin already exists (avoid duplicates)
4. Create Employee Checkin records in Frappe
5. Return summary of created/skipped/errors

## Data Mapping

### Device Entry → Employee Checkin Record

**Device Entry (from biometric device):**
```json
{
  "device_uid": "1",
  "punch_time": "2026-06-01T08:30:00+00:00",
  "punch_type": "IN",
  "raw_status": 0
}
```

**Frappe Employee Checkin Record:**
```json
{
  "doctype": "Employee Checkin",
  "employee": "HR-EMP-00001",
  "employee_name": "John Doe",
  "log_type": "IN",
  "time": "2026-06-01 08:30:00",
  "skip_auto_attendance": 1,
  "latitude": 0,
  "longitude": 0,
  "offshift": 1
}
```

### Punch Type Mapping

| Device | Frappe |
|--------|--------|
| IN | IN |
| OUT | OUT |
| UNKNOWN | OUT |

## Features

✅ **Automatic Device-to-Employee Mapping** - Via `attendance_device_id` field  
✅ **Duplicate Detection** - Won't create duplicate checkins  
✅ **Batch Processing** - Handles 1000+ records efficiently  
✅ **Dry Run Mode** - Test before creating records  
✅ **Error Handling** - Logs and tracks failed syncs  
✅ **Skip Auto Attendance** - Set to 1 (skips auto attendance calculation)  
✅ **Caching** - Device ID to employee lookup cached for performance  

## API Endpoints

### POST /api/sync/frappe

Sync device entries to Frappe Employee Checkin records.

**Query Parameters:**
- `dry_run` (boolean, optional) - If true, don't create records

**Request:**
```json
{
  "dry_run": false
}
```

**Response:**
```json
{
  "ok": true,
  "message": "Sync completed",
  "results": {
    "total": 1000,
    "created": 850,
    "skipped": 140,
    "errors": 10,
    "errors_list": [
      {
        "device_id": "7",
        "employee": "HR-EMP-00007",
        "time": "2026-06-01 12:00:00",
        "error": "..."
      }
    ]
  }
}
```

### GET /api/sync/device-mapping

Get unmapped device IDs.

**Response:**
```json
{
  "ok": true,
  "unmapped_count": 2,
  "unmapped_ids": ["7", "8"]
}
```

### POST /api/sync/map-device

Manually map a device ID to an employee.

**Request:**
```json
{
  "device_id": "7",
  "employee_id": "HR-EMP-00007"
}
```

**Response:**
```json
{
  "ok": true,
  "message": "Device mapped to employee",
  "results": {
    "updated": 1,
    "errors": 0
  }
}
```

## Workflow

```
Device (19k entries)
        ↓
   capture_device_data()
        ↓
device_dumps/latest_dump.json
        ↓
   Process entries
        ↓
Store in database (attendances table)
        ↓
sync_device_entries_to_frappe()
        ↓
    1. Get employee by device_id
    2. Check for duplicates
    3. Create Employee Checkin
        ↓
Frappe Employee Checkin Records
```

## Troubleshooting

| Issue | Solution |
|-------|----------|
| "No employee found for device_id" | Set `attendance_device_id` in Employee record matching device user ID |
| "Duplicate checkin skipped" | Normal - system prevents duplicate records within ±5 minutes |
| Sync errors in `errors_list` | Check employee exists in Frappe and has correct ID format |
| "Frappe client not available" | Ensure Frappe connection is configured in config.json |
| Slow sync | May need pagination for >10k entries; check Frappe performance |

## Examples

### Example: Full Workflow

```bash
# 1. Check unmapped devices
curl http://localhost:5000/api/sync/device-mapping \
  -H "Cookie: session=..."

# Output: device IDs 1, 2, 3 need mapping

# 2. Map each device to employee
for device_id in 1 2 3; do
  curl -X POST http://localhost:5000/api/sync/map-device \
    -H "Content-Type: application/json" \
    -H "Cookie: session=..." \
    -d "{\"device_id\": \"$device_id\", \"employee_id\": \"HR-EMP-0000$device_id\"}"
done

# 3. Test sync (dry run)
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=..." \
  -d '{"dry_run": true}'

# 4. Actual sync
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=..."

# 5. Check results
curl http://localhost:5000/api/stats \
  -H "Cookie: session=..."
```

### Example: Sync in Python

```python
from connector.frappe_client import get_frappe_client
from connector.frappe_sync import sync_device_entries_to_frappe
from connector.database import get_attendance_records

# Get Frappe client
frappe = get_frappe_client()

# Get last 500 entries
entries = get_attendance_records(limit=500, synced=False)

# Sync to Frappe (dry run)
results = sync_device_entries_to_frappe(frappe, entries, dry_run=True)

print(f"Would create: {results['created']}")
print(f"Would skip: {results['skipped']}")
print(f"Errors: {results['errors']}")

# Actual sync
if results['errors'] == 0:
    results = sync_device_entries_to_frappe(frappe, entries, dry_run=False)
```

## Configuration

No additional configuration needed! The system uses:
- Employee `attendance_device_id` field (standard Frappe)
- Frappe API credentials from `config.json`
- Database connection for attendance records

## Security

- Requires login to access sync endpoints
- Frappe API credentials configured securely
- Readonly operations to Frappe (get employee) and writes (create checkin)
- Error messages don't leak sensitive data

