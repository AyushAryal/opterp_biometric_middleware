"""
connector/engine — the bidirectional sync flows, all speaking the canonical model.

    attendance   device → HRMS   (punches)
    provisioning HRMS → device   (employees → device users)
    templates    ↕               (enroll-once biometric distribution)
    commands     control → device (durable command queue)
    corrections  HRMS → device   (checkin edits/deletes; opt-in)

Each flow takes already-built driver/connector objects so it stays ignorant of vendor
and backend specifics.
"""
from connector.engine import attendance, commands, corrections, provisioning, templates

__all__ = ["attendance", "provisioning", "templates", "commands", "corrections"]
