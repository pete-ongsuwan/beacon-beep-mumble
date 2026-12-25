"""Process exit codes. They are part of the interface: systemd and the docs rely on them."""

EXIT_OK = 0
EXIT_FAILURE = 1        # connection, login, channel or beep failed; --history cannot read the file
EXIT_CONFIG_ERROR = 2   # config file missing or invalid, or a bad command line combination
EXIT_NO_OPUS = 3        # pymumble cannot be loaded (libopus not installed)
