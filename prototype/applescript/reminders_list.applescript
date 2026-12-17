-- argv: optional list name. Prints: name TAB due (ISO or empty) TAB list name
on run argv
	set lst to ""
	if (count of argv) > 0 then set lst to item 1 of argv
	set out to {}
	tell application "Reminders"
		if lst is not "" and (exists list lst) then
			set rs to (reminders of list lst whose completed is false)
		else
			set rs to (reminders whose completed is false)
		end if
		set n to 0
		repeat with r in rs
			set n to n + 1
			if n > 30 then exit repeat
			set dd to due date of r
			if dd is missing value then
				set ds to ""
			else
				set ds to (dd as «class isot» as string)
			end if
			set end of out to (name of r) & tab & ds & tab & (name of container of r)
		end repeat
	end tell
	set AppleScript's text item delimiters to linefeed
	return out as text
end run
