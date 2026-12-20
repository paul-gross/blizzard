"""Runner-side shell attempt boundaries, from isolated mint through durable delivery."""

from winter_fleet.foundation.crash import crashpoint

MINT_RESPONSE = crashpoint("shell.after-mint-response.before-ack", "isolated mint answered; disposition not durable")
BEFORE_RUNNING = crashpoint("shell.after-ready.before-running", "supervisor ready; identity not yet durable")
RUNNING = crashpoint("shell.after-running.before-release", "supervisor identity durable; start barrier held")
ACTIVE_COMMAND = crashpoint("shell.active-command", "command tree running under the supervisor")
CAPTURED = crashpoint("shell.after-capture.before-buffer", "last result captured; submission not durable")
BUFFERED = crashpoint("shell.after-buffer.before-flush", "submission and submitted event committed together")
REMOTE_APPLY = crashpoint("shell.after-apply.before-disposition", "hub answered; local disposition not durable")
DISPOSITION = crashpoint("shell.after-disposition.before-ack", "local disposition durable; submission still pending")
