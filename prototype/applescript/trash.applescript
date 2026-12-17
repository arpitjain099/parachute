-- argv: POSIX paths. Moves each to the Trash with Finder (so Put Back works)
-- and prints the item's new path in the Trash, one per line.
on run argv
	set out to {}
	tell application "Finder"
		repeat with p in argv
			set t to delete ((POSIX file (contents of p)) as alias)
			set end of out to POSIX path of (t as alias)
		end repeat
	end tell
	set AppleScript's text item delimiters to linefeed
	return out as text
end run
