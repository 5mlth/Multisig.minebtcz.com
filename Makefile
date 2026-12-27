.PHONY: check install update compile existing configure
check:
	./install.sh --check
install:
	sudo ./install.sh
update:
	sudo ./install.sh --precompiled
compile:
	sudo ./install.sh --compile
existing:
	sudo ./install.sh --existing
configure:
	sudo ./install.sh --configure
