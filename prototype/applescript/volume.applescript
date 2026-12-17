-- argv: mode (set, up, down, mute, unmute), level
on run argv
	set m to item 1 of argv
	if m is "set" then
		set volume output volume ((item 2 of argv) as integer)
		set volume without output muted
	else if m is "mute" then
		set volume with output muted
	else if m is "unmute" then
		set volume without output muted
	else if m is "up" or m is "down" then
		set cur to output volume of (get volume settings)
		if m is "up" then
			set nv to cur + 10
		else
			set nv to cur - 10
		end if
		if nv > 100 then set nv to 100
		if nv < 0 then set nv to 0
		set volume output volume nv
		set volume without output muted
	end if
	set s to get volume settings
	return ((output volume of s) as text) & tab & ((output muted of s) as text)
end run
