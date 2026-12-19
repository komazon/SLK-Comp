PYTHON ?= python
SOURCE ?= kilo.c
TARGET ?= silk-os
OUTPUT ?= kilo.silk
ROOT := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
INCLUDE_DIRS ?= -I "$(ROOT)include"
PY_SOURCES := $(wildcard $(ROOT)silkc/*.py)
HEADERS := $(wildcard $(ROOT)include/*.h)

ifneq ($(words $(SOURCE)),1)
$(error SOURCE must name exactly one .c translation unit)
endif
ifneq ($(suffix $(SOURCE)),.c)
$(error SOURCE must be a .c file; CMakeLists.txt is a build description, not C source)
endif

.PHONY: all compile help

all: $(OUTPUT)

compile: $(OUTPUT)

$(OUTPUT): $(SOURCE) $(ROOT)silkcc.py $(PY_SOURCES) $(HEADERS)
	$(PYTHON) "$(ROOT)silkcc.py" "$(SOURCE)" --target "$(TARGET)" $(INCLUDE_DIRS) -o "$(OUTPUT)"

help:
	@echo Usage: silkcc make SOURCE=path/to/file.c TARGET=silk-os OUTPUT=program.silk
