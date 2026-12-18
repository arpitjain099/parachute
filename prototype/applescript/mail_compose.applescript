-- argv: to address (may be empty), subject, body, then zero or more POSIX file paths to attach.
-- Opens a visible Apple Mail draft; the user reviews it and presses Send.
-- All values arrive as arguments; nothing is spliced into this script.
on run argv
	set toAddr to item 1 of argv
	set subj to item 2 of argv
	set bodyText to item 3 of argv
	tell application "Mail"
		set m to make new outgoing message with properties {subject:subj, content:bodyText & return & return, visible:true}
		tell m
			if toAddr is not "" then make new to recipient at end of to recipients with properties {address:toAddr}
			repeat with i from 4 to (count of argv)
				set f to POSIX file (item i of argv)
				make new attachment with properties {file name:(f as alias)} at after the last paragraph
			end repeat
		end tell
		activate
	end tell
	return "ok:" & ((count of argv) - 3)
end run
