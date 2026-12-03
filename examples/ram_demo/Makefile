export PYTHONPATH := ../../.:$(PYTHONPATH)

all: build

build:
	python3 -m corsair

sim: build
	@set -e; \
	ALTERA_LIB=$$(python3 ../../scripts/compile_altera_libs.py --std=08 --print-path); \
	mkdir -p sim_work; \
	ghdl -a --std=08 --ieee=synopsys -fexplicit -frelaxed -Wno-hide -P$$ALTERA_LIB --workdir=sim_work hw/regs.vhd; \
	ghdl -a --std=08 --ieee=synopsys -fexplicit -frelaxed -Wno-hide -P$$ALTERA_LIB --workdir=sim_work hw/simple_dsp.vhd; \
	ghdl -a --std=08 --ieee=synopsys -fexplicit -frelaxed -Wno-hide -P$$ALTERA_LIB --workdir=sim_work tb/tb_simple_dsp.vhd; \
	(cd sim_work && ghdl -e --std=08 --ieee=synopsys -fexplicit -frelaxed -Wno-hide -P$$ALTERA_LIB tb_simple_dsp); \
	(cd sim_work && ghdl -r --std=08 --ieee=synopsys -fexplicit -frelaxed -Wno-hide -P$$ALTERA_LIB tb_simple_dsp --stop-time=50us)

clean:
	@rm -rf hw/regs.vhd doc sw sim_work

.PHONY: all build sim clean
