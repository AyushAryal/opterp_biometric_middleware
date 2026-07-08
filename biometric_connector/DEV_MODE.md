# Development Mode Guide

## Overview

Development Mode (`DEV_MODE`) allows you to develop and test the biometric connector without needing a physical biometric device. It provides realistic mock data that simulates actual device responses.

## Enabling Dev Mode

### Via Environment Variable

```bash
# Start the service in dev mode
export DEV_MODE=true
python run.py start

# Or in one command
DEV_MODE=true python run.py start
```

### Via Docker

```bash
docker run -e DEV_MODE=true biometric-connector:latest
```

### Disabling Dev Mode

```bash
export DEV_MODE=false
python run.py start

# Or clear the variable
unset DEV_MODE
python run.py start
```

## What Dev Mode Provides

### Mock Users
5 sample users with realistic data:
- **User IDs**: 1-5
- **Names**: John Doe, Jane Smith, Alice Johnson, Bob Wilson, Charlie Brown
- **Privilege Levels**: Regular users (0) and supervisors (1)
- **Groups**: Default organization groups

### Mock Attendance Data
- **Sample Period**: Last 48 hours
- **Realism**: 
  - 2-4 entries per user per day
  - Random check-in/check-out times (±30 minutes variation)
  - Realistic punch patterns (morning and evening shifts)
  - 80% have both check-in and check-out

### Mock Device Responses
- **Connection Test**: Always succeeds with realistic device info
- **Serial Number**: ZKT191220190001
- **Firmware**: 201911
- **User Count**: 5 (matching sample users)

## Development Workflow

### 1. Start Service in Dev Mode
```bash
cd biometric_connector
DEV_MODE=true python run.py start
```

### 2. Access Web UI
- **URL**: http://localhost:5000
- **Default Credentials**: Check `config.json` for username/password

### 3. Test Features
- **Dashboard**: View mock statistics and entry counts
- **Entries**: Browse sample check-in/check-out records with filtering
- **Device Users**: View list of sample users
- **Sync**: Test sync flow with mock data

### 4. View Logs
```bash
tail -f biometric_connector/logs/connector.log
```

Look for messages like:
```
🔧 DEV_MODE enabled — using mock device data
Mock: Returning 5 users
Mock: Generated 50 mock entries
```

## Implementation Details

### Files Involved

1. **`connector/mock_device.py`** (NEW)
   - Provides mock data generation functions
   - `MOCK_USERS`: Sample user definitions
   - `generate_mock_entries()`: Realistic attendance generation
   - `mock_fetch_users()`, `mock_fetch_entries()`, `mock_test_connection()`

2. **`connector/device.py`** (MODIFIED)
   - Checks `DEV_MODE` environment variable at startup
   - Routes all device calls to mock functions when enabled
   - Transparent to the rest of the system

3. **`connector/templates/dashboard.html`** (MODIFIED)
   - Shows yellow warning banner when dev mode is active
   - Helps developers remember they're not using real data

### Code Paths

When `DEV_MODE=true`:

```
fetch_attendance() ─┐
fetch_device_users() ├─→ Check DEV_MODE ─→ Use mock_device.py functions
test_connection() ──┘
fetch_device_entries() ─┘
```

Real device calls are bypassed entirely, no network overhead.

## Testing Checklist

Use dev mode to verify these features work correctly:

- [ ] Dashboard loads without errors
- [ ] Stats display correctly (total, synced, pending)
- [ ] Entries page loads and displays 50 records
- [ ] Search/filter functionality works
- [ ] User modal displays 5 sample users
- [ ] Sync button triggers successfully
- [ ] Device test returns mock device info
- [ ] Logs view works
- [ ] Config page loads
- [ ] All routes are accessible

## Switching to Production

1. Ensure biometric device is reachable and configured
2. Update `config.json` with correct device IP/port
3. Start without DEV_MODE:
   ```bash
   unset DEV_MODE
   python run.py start
   ```
4. Monitor logs for real device connection:
   ```
   Connected to device 192.168.1.100:4370 (attempt 1)
   ```

## Troubleshooting

### "TemplateNotFound" errors in dev mode?
The templates are found correctly in dev mode. If you see this, ensure you're running from the biometric_connector directory.

### Dev mode still connecting to real device?
Check:
```bash
echo $DEV_MODE  # Should print "true"
```

If not set, the command didn't take. Try:
```bash
export DEV_MODE=true
python run.py start
```

### Want different mock data?
Edit `connector/mock_device.py`:
- `MOCK_USERS`: Add/remove sample users
- `generate_mock_entries()`: Adjust entry generation logic
- Regenerate entries by restarting the service

## Sample Cron Job for Dev Testing

```bash
# Run hourly dev mode tests
0 * * * * cd /home/shark/Documents/dev/attendance_installers/biometric_connector && DEV_MODE=true python run.py status >> /tmp/dev_test.log 2>&1
```
