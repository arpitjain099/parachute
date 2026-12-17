-- argv: title, has due ("1"/"0"), year, month, day, hour, minute, list name ("" = default)
on run argv
	set t to item 1 of argv
	set hasDue to item 2 of argv
	set lst to item 8 of argv
	set d to missing value
	if hasDue is "1" then
		set d to current date
		set day of d to 1
		set year of d to (item 3 of argv) as integer
		set month of d to (item 4 of argv) as integer
		set day of d to (item 5 of argv) as integer
		set hours of d to (item 6 of argv) as integer
		set minutes of d to (item 7 of argv) as integer
		set seconds of d to 0
	end if
	tell application "Reminders"
		if lst is not "" and (exists list lst) then
			set L to list lst
		else
			set L to default list
		end if
		if d is missing value then
			make new reminder at end of L with properties {name:t}
		else
			make new reminder at end of L with properties {name:t, due date:d, remind me date:d}
		end if
		return name of L
	end tell
end run
