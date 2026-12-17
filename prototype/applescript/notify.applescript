on run argv
	set msg to item 1 of argv
	set ttl to item 2 of argv
	set sub to item 3 of argv
	if sub is "" then
		display notification msg with title ttl
	else
		display notification msg with title ttl subtitle sub
	end if
end run
