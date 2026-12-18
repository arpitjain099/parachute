-- POSIX paths of the items selected in the frontmost Finder window, one per line.
-- Returns "" when Finder is not running or nothing is selected, and "!background"
-- when Finder is not the frontmost app (an old selection in a window behind is
-- not what "this" means). Takes no arguments.
on run argv
	if application "Finder" is not running then return ""
	set out to ""
	tell application "Finder"
		if not frontmost then return "!background"
		set sel to selection
		repeat with f in sel
			try
				set out to out & POSIX path of (f as alias) & linefeed
			end try
		end repeat
	end tell
	return out
end run
