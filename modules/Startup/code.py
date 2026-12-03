# Entry point: installs the theming layer, taking the environment from the gateway address this Designer launched with.
def Activate(env=None):
	if not env:
		import java.lang.System as Sys
		# an unknown gateway installs without an environment instead of raising
		env = lib.Environments.ADDRESSES.get(Sys.getProperty("javaws.sr.gateway.addr.0"))
	lib.Theming.Install(env)
