-- Jarvis.app : ouvre le tunnel vers la VM (jarvis-tunnel.sh, relancé après chaque coupure) puis la page de Jarvis.
-- Fabriquée par deploy/mac/jarvis-app.sh, qui remplace __HOST__, __PORTS__ et __URL__.
-- Clic sur l'icône déjà ouverte : rouvre la page. Quitter : arrête le tunnel.
property sshHost : "__HOST__"
property tunnelPorts : "__PORTS__"
property pageURL : "__URL__"
global tunnelPid

on run
	set tunnel to POSIX path of (path to resource "jarvis-tunnel.sh")
	set tunnelPid to do shell script "/bin/sh " & quoted form of tunnel & " " & quoted form of sshHost & " " & tunnelPorts & ¬
		" >> \"$HOME/Library/Logs/jarvis-tunnel.log\" 2>&1 & echo $!"
	openPage(15)
end run

on reopen
	openPage(5)
end reopen

on quit
	try
		do shell script "kill " & tunnelPid
	end try
	continue quit
end quit

-- Attend que Jarvis réponde (au plus `seconds` secondes), puis ouvre la page dans le navigateur.
on openPage(seconds)
	do shell script "for i in $(seq " & seconds & "); do curl -s -o /dev/null --max-time 2 " & pageURL & " && break; sleep 1; done; open " & pageURL
end openPage
