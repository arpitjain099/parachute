-- Test fixture: returns its arguments joined by a separator, unchanged.
on run argv
	set AppleScript's text item delimiters to "<SEP>"
	return argv as text
end run
