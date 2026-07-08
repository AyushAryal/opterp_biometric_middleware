# Dev Mode Quick Reference

## Start Dev Mode
```bash
cd biometric_connector
DEV_MODE=true python run.py start
```

## What You Get
✓ **5 Sample Users** (IDs 1-5)  
✓ **50 Mock Entries** from last 48 hours  
✓ **Realistic Patterns** - Check-in/out times with ±30min variation  
✓ **No Device Needed** - Works offline, perfect for development

## Sample Data
```
User 1: John Doe (Regular)
User 2: Jane Smith (Regular)
User 3: Alice Johnson (Regular)
User 4: Bob Wilson (Regular)
User 5: Charlie Brown (Supervisor)

Time Range: Last 48 hours
Entry Pattern: 2-4 entries per user per day
Check-in Time: 08:00 (±30 min)
Check-out Time: 17:00 (±30 min)
```

## Access Points
- Dashboard: Shows "🔧 DEV MODE" banner
- Entries page: Browse 50 sample records
- Device users: View 5 sample users
- Test device: Returns mock device info
- Sync: Works with mock data in DB

## Key Features
- **Zero network calls** to physical device
- **Instant responses** - no timeouts
- **Realistic data** - patterns match real usage
- **Easy switching** - just toggle DEV_MODE env var
- **Fully transparent** - rest of system works identically

## Example Workflow
```bash
# Terminal 1: Start dev mode
DEV_MODE=true python run.py start

# Terminal 2: Check what happened
tail -f biometric_connector/logs/connector.log

# Browser: Visit http://localhost:5000
# Login → Dashboard → See dev mode banner
# Try: Entries, Users, Sync buttons
```

## Files Involved
- `connector/mock_device.py` - Mock data provider
- `connector/device.py` - Routes to mock when DEV_MODE=true
- `connector/web/__init__.py` - Handles template paths
- `connector/templates/dashboard.html` - Shows dev mode warning

## Pro Tips
1. **Modify mock data**: Edit `MOCK_USERS` and `generate_mock_entries()` in `mock_device.py`
2. **Test with real device**: `unset DEV_MODE && python run.py start`
3. **Check logs**: Search for "DEV_MODE" to confirm it's active
4. **Performance**: Dev mode is lightning fast - useful for UI testing

## Troubleshooting
| Issue | Solution |
|-------|----------|
| "TemplateNotFound" | Run from `biometric_connector/` directory |
| Still using real device | Check: `echo $DEV_MODE` should be "true" |
| Can't import mock_device | Ensure in biometric_connector/ dir, then: `export PYTHONPATH=.` |
| Dashboard shows no dev banner | DEV_MODE variable not set - try: `export DEV_MODE=true` |
