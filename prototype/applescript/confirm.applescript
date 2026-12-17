-- argv: title, message, timeout seconds, can edit ("1" or "0"), default button ("Confirm" or "Cancel")
on run argv
	set ttl to item 1 of argv
	set msg to item 2 of argv
	set secs to (item 3 of argv) as integer
	set canEdit to item 4 of argv
	set defBtn to "Confirm"
	if (count of argv) > 4 then set defBtn to item 5 of argv
	activate
	if canEdit is "1" then
		set btns to {"Cancel", "Edit…", "Confirm"}
	else
		set btns to {"Cancel", "Confirm"}
	end if
	try
		set r to display dialog msg with title ttl buttons btns default button defBtn cancel button "Cancel" with icon caution giving up after secs
	on error number -128
		return "cancel"
	end try
	if gave up of r then return "timeout"
	set b to button returned of r
	if b is "Confirm" then return "run"
	if b is "Edit…" then return "edit"
	return "cancel"
end run
