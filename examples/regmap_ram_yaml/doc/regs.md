# Register map with RAM regions

Created with [Corsair](https://github.com/esynr3z/corsair) vgit-latest.

## Conventions

| Access mode | Description               |
| :---------- | :------------------------ |
| rw          | Read and Write            |
| rw1c        | Read and Write 1 to Clear |
| rw1s        | Read and Write 1 to Set   |
| ro          | Read Only                 |
| roc         | Read Only to Clear        |
| roll        | Read Only / Latch Low     |
| rolh        | Read Only / Latch High    |
| wo          | Write only                |
| wosc        | Write Only / Self Clear   |

## Register map summary

Base address: 0x00000000

| Address range    | Name                     | Type     | Size                | Description |
| :---             | :---                     | :---     | :---                | :---        |
| 0x0000..0x0003   | [CTRL](#ctrl)            | Register | 4 B                 | Control register |
| 0x1000..0x1fff   | [SAMPLE_RAM](#sample_ram) | RAM      | 4096 B (1024 x 32b) | Shared sample memory |
| 0x2000..0x2003   | [STATUS](#status)        | Register | 4 B                 | Status register |
| 0x3000..0x33ff   | [CONFIG_RAM](#config_ram) | RAM      | 1024 B (256 x 32b)  | Shared configuration memory |

## CTRL

Control register

Address offset: 0x0000

Reset value: 0x00000000

![ctrl](md_img/ctrl.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| -                | 31:1   | -               | 0x0000000  | Reserved |
| ENABLE           | 0      | rw              | 0x0        | Enable processing |

Back to [Register map](#register-map-summary).

## SAMPLE_RAM

Shared sample memory

| Parameter                | Value |
| :---                     | :---  |
| Type                     | True dual-port RAM (`altsyncram`) |
| Base address offset      | `0x1000` |
| Last word address offset | `0x1ffc` |
| Byte address range       | `0x1000..0x1fff` |
| Depth                    | 1024 words |
| Word width               | 32 bits (4 bytes) |
| Total size               | 4096 bytes |
| Software access (Port A) | `rw` (32-bit word access, 4-bit byte enables `byteenable[3:0]`) |
| Word-addressing formula  | `byte_offset(i) = 0x1000 + 4 * i` (`0 <= i < 1024`) |

**FPGA-side interface (Port B)**

| Signal | Direction | Width | Description |
| :--- | :--- | :--- | :--- |
| `ram_sample_ram_addr` | in | 10 (`[9:0]`) | Zero-based word index (`0..1023`) |
| `ram_sample_ram_wdata` | in | 32 (`[31:0]`) | Full-word write data |
| `ram_sample_ram_rdata` | out | 32 (`[31:0]`) | Continuous synchronous read data (1-cycle latency) |
| `ram_sample_ram_we` | in | 1 | Active-high synchronous write enable |

**Timing, reset, and concurrent access**

- **Latency**: Both Port A (Avalon-MM software side) and Port B (FPGA fabric side) operate synchronously on the rising edge of `clk` with 1-cycle read latency (`outdata_reg_a/b = "UNREGISTERED"`). Port B has no read enable and performs continuous synchronous reads (data for `addr` sampled at cycle `T` is valid on `rdata` at cycle `T+1`). Port A writes have 0 wait states when idle and support 4-bit `byteenable`.
- **Reset & initialization**: Memory initializes to `0` on FPGA configuration (`power_up_uninitialized = "FALSE"`). Runtime `rst` clears the Avalon-MM controller (`readdatavalid = '0'`) and blocks Port A writes while preserving RAM contents and without gating Port B.
- **Concurrent access**: Simultaneous Port A and Port B accesses to different addresses complete normally. Simultaneous reads of the same address return identical data 1 cycle later. Same-port read-during-write mode is `NEW_DATA_NO_NBE_READ`; mixed-port same-address read-during-write is `DONT_CARE`. Simultaneous writes to the same address from both ports are undefined (no hardware arbitration; caller responsibility).

Back to [Register map](#register-map-summary).

## STATUS

Status register

Address offset: 0x2000

Reset value: 0x00000000

![status](md_img/status.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| -                | 31:1   | -               | 0x0000000  | Reserved |
| READY            | 0      | ro              | 0x0        | Processing ready |

Back to [Register map](#register-map-summary).

## CONFIG_RAM

Shared configuration memory

| Parameter                | Value |
| :---                     | :---  |
| Type                     | True dual-port RAM (`altsyncram`) |
| Base address offset      | `0x3000` |
| Last word address offset | `0x33fc` |
| Byte address range       | `0x3000..0x33ff` |
| Depth                    | 256 words |
| Word width               | 32 bits (4 bytes) |
| Total size               | 1024 bytes |
| Software access (Port A) | `rw` (32-bit word access, 4-bit byte enables `byteenable[3:0]`) |
| Word-addressing formula  | `byte_offset(i) = 0x3000 + 4 * i` (`0 <= i < 256`) |

**FPGA-side interface (Port B)**

| Signal | Direction | Width | Description |
| :--- | :--- | :--- | :--- |
| `ram_config_ram_addr` | in | 8 (`[7:0]`) | Zero-based word index (`0..255`) |
| `ram_config_ram_wdata` | in | 32 (`[31:0]`) | Full-word write data |
| `ram_config_ram_rdata` | out | 32 (`[31:0]`) | Continuous synchronous read data (1-cycle latency) |
| `ram_config_ram_we` | in | 1 | Active-high synchronous write enable |

**Timing, reset, and concurrent access**

- **Latency**: Both Port A (Avalon-MM software side) and Port B (FPGA fabric side) operate synchronously on the rising edge of `clk` with 1-cycle read latency (`outdata_reg_a/b = "UNREGISTERED"`). Port B has no read enable and performs continuous synchronous reads (data for `addr` sampled at cycle `T` is valid on `rdata` at cycle `T+1`). Port A writes have 0 wait states when idle and support 4-bit `byteenable`.
- **Reset & initialization**: Memory initializes to `0` on FPGA configuration (`power_up_uninitialized = "FALSE"`). Runtime `rst` clears the Avalon-MM controller (`readdatavalid = '0'`) and blocks Port A writes while preserving RAM contents and without gating Port B.
- **Concurrent access**: Simultaneous Port A and Port B accesses to different addresses complete normally. Simultaneous reads of the same address return identical data 1 cycle later. Same-port read-during-write mode is `NEW_DATA_NO_NBE_READ`; mixed-port same-address read-during-write is `DONT_CARE`. Simultaneous writes to the same address from both ports are undefined (no hardware arbitration; caller responsibility).

Back to [Register map](#register-map-summary).
