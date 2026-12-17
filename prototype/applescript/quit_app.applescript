on run argv
	set n to item 1 of argv
	if application n is running then
		tell application n to quit
		return "quit"
	end if
	return "not running"
end run
