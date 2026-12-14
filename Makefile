# vmerge - build the container image and install the wrapper script.
#
#   make build            build the container image
#   make install          install wrapper to $(BINDIR)/$(BIN_NAME) (builds first)
#   make clean            remove the container image
#
# Overridable: IMAGE, ENGINE, PREFIX, BINDIR, BIN_NAME
#   e.g. make install BIN_NAME=vmerge.sh

IMAGE    ?= localhost/vmerge:latest
ENGINE   ?= $(shell command -v podman >/dev/null 2>&1 && echo podman || echo docker)
PREFIX   ?= $(HOME)/.local
BINDIR   ?= $(PREFIX)/bin
BIN_NAME ?= vmerge

SRC_DIR  := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
TARGET   := $(BINDIR)/$(BIN_NAME)

.PHONY: all build install clean help

all: build

help:
	@sed -n '2,8p' $(firstword $(MAKEFILE_LIST)) | sed 's/^# \{0,1\}//'

build:
	$(ENGINE) build -t $(IMAGE) -f $(SRC_DIR)/Containerfile $(SRC_DIR)

# Copy the wrapper, pinning SRC_DIR to this checkout (so the installed copy can
# still auto-rebuild) and defaulting IMAGE to the one built here.
install: build
	install -d $(BINDIR)
	sed -e 's|^SRC_DIR=.*|SRC_DIR="$${VMERGE_SRC_DIR:-$(SRC_DIR)}"|' \
	    -e 's|^IMAGE=.*|IMAGE="$${VMERGE_IMAGE:-$(IMAGE)}"|' \
	    $(SRC_DIR)/vmerge.sh > $(TARGET).tmp
	install -m 0755 $(TARGET).tmp $(TARGET)
	rm -f $(TARGET).tmp
	@echo "installed $(TARGET)"
	@case ":$$PATH:" in *":$(BINDIR):"*) ;; \
	  *) echo "note: $(BINDIR) is not in your PATH";; esac

clean:
	-$(ENGINE) rmi $(IMAGE)
