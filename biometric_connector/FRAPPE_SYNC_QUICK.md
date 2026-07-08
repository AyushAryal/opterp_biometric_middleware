# Frappe Employee Checkin Sync - Quick Reference

## Setup in 3 Steps

### 1. Set Device IDs on Employees

In Frappe HR Module:
```
Employee: HR-EMP-00001
Name: John Doe
attendance_device_id: 1    ← User ID from biometric device
```

### 2. Click Dashboard Button

Dashboard now has **Frappe Sync** section:
- 🔍 **Check Unmapped Devices** - See which device IDs need mapping
- 📋 **Sync (Dry Run)** - Test before creating records
- ✓ **Sync to OPTERP** - Create Employee Checkin records

### 3. Verify in Frappe

Check Employee Checkin records created with:
- Employee ID linked
- Punch time from device
- Log type (IN/OUT)
- Skip Auto Attendance enabled

## Complete Workflow

```
1. Capture device dump (while connected)
   ↓
2. Set attendance_device_id on employees
   ↓
3. Check unmapped devices
   ↓
4. Run sync (dry run first)
   ↓
5. Run actual sync
   ↓
6. Verify records in Frappe
```

## API Commands

### Check Unmapped Devices
```bash
curl http://localhost:5000/api/sync/device-mapping \
  -H "Cookie: session=YOUR_SESSION"
```

### Map Single Device
```bash
curl -X POST http://localhost:5000/api/sync/map-device \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION" \
  -d '{"device_id": "1", "employee_id": "HR-EMP-00001"}'
```

### Sync Dry Run
```bash
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION" \
  -d '{"dry_run": true}'
```

### Sync Actual
```bash
curl -X POST http://localhost:5000/api/sync/frappe \
  -H "Content-Type: application/json" \
  -H "Cookie: session=YOUR_SESSION"
```

## What Gets Synced

For each device entry:
- **Device UID** → **Employee** (via attendance_device_id)
- **Punch Time** → **Time** (ISO 8601 to YYYY-MM-DD HH:MM:SS)
- **Punch Type** (IN/OUT) → **Log Type** (IN/OUT)
- **Metadata**: skip_auto_attendance=1, latitude=0, longitude=0, offshift=1

## Result Format

```json
{
  "total": 1000,           // Total records processed
  "created": 850,          // New Employee Checkin records created
  "skipped": 140,          // Existing or unmapped records
  "errors": 10,            // Failed to create
  "errors_list": [...]     // Details of failures
}
```

## Troubleshooting

**"No employee found"**
- Set `attendance_device_id` in Employee record matching device user ID

**"Duplicate checkin skipped"**
- Normal behavior - prevents duplicate records

**"Frappe client not available"**
- Check Frappe connection in config.json

**Slow sync**
- Check Frappe performance; may need to sync smaller batches

## Example Data

**Device Entry:**
```json
{
  "device_uid": "1",
  "punch_time": "2026-06-01T08:30:00+00:00",
  "punch_type": "IN",
  "raw_status": 0
}
```

**Created Frappe Record:**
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

## Key Features

✅ Automatic device-to-employee mapping via `attendance_device_id`
✅ Bulk sync of 1000+ records efficiently
✅ Duplicate detection (won't create duplicates)
✅ Dry run mode to test before committing
✅ Detailed error reporting
✅ Database-backed with transaction support
✅ Caching for performance

