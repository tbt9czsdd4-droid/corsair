# Simple DSP Register Map with Implied Addresses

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
| 0x0004..0x0007   | [LEN](#len)              | Register | 4 B                 | Transfer length register |
| 0x0008..0x0107   | [DATA_RAM](#data_ram)    | RAM      | 256 B (64 x 32b)    | Shared 64-word (256-byte) data buffer |
| 0x0108..0x010b   | [STATUS](#status)        | Register | 4 B                 | Processing status register |
| 0x010c..0x010f   | [CHECKSUM](#checksum)    | Register | 4 B                 | 32-bit sum of processed words |

## CTRL

Control register

Address offset: 0x0000

Reset value: 0x00000000

![ctrl](md_img/ctrl.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| -                | 31:16  | -               | 0x0000     | Reserved |
| OFFSET           | 15:8   | rw              | 0x00       | Constant offset added to each DATA_RAM word |
| -                | 7:1    | -               | 0x0        | Reserved |
| START            | 0      | wosc            | 0x0        | Pulse 1 to start processing DATA_RAM |

Back to [Register map](#register-map-summary).

## LEN

Transfer length register

Address offset: 0x0004

Reset value: 0x00000000

![len](md_img/len.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| -                | 31:7   | -               | 0x000000   | Reserved |
| COUNT            | 6:0    | rw              | 0x0        | Number of 32-bit words to process (1..64) |

Back to [Register map](#register-map-summary).

## DATA_RAM

Shared 64-word (256-byte) data buffer

| Parameter                | Value |
| :---                     | :---  |
| Type                     | True dual-port RAM (`altsyncram`) |
| Base address offset      | `0x0008` |
| Last word address offset | `0x0104` |
| Byte address range       | `0x0008..0x0107` |
| Depth                    | 64 words |
| Word width               | 32 bits (4 bytes) |
| Total size               | 256 bytes |
| Software access (Port A) | `rw` (32-bit word access, 4-bit byte enables `byteenable[3:0]`) |
| Word-addressing formula  | `byte_offset(i) = 0x0008 + 4 * i` (`0 <= i < 64`) |

**FPGA-side interface (Port B)**

| Signal | Direction | Width | Description |
| :--- | :--- | :--- | :--- |
| `ram_data_ram_addr` | in | 6 (`[5:0]`) | Zero-based word index (`0..63`) |
| `ram_data_ram_wdata` | in | 32 (`[31:0]`) | Full-word write data |
| `ram_data_ram_rdata` | out | 32 (`[31:0]`) | Continuous synchronous read data (1-cycle latency) |
| `ram_data_ram_we` | in | 1 | Active-high synchronous write enable |

**Timing, reset, and concurrent access**

- **Latency**: Both Port A (Avalon-MM software side) and Port B (FPGA fabric side) operate synchronously on the rising edge of `clk` with 1-cycle read latency (`outdata_reg_a/b = "UNREGISTERED"`). Port B has no read enable and performs continuous synchronous reads (data for `addr` sampled at cycle `T` is valid on `rdata` at cycle `T+1`). Port A writes have 0 wait states when idle and support 4-bit `byteenable`.
- **Reset & initialization**: Memory initializes to `0` on FPGA configuration (`power_up_uninitialized = "FALSE"`). Runtime `rst` clears the Avalon-MM controller (`readdatavalid = '0'`) and blocks Port A writes while preserving RAM contents and without gating Port B.
- **Concurrent access**: Simultaneous Port A and Port B accesses to different addresses complete normally. Simultaneous reads of the same address return identical data 1 cycle later. Same-port read-during-write mode is `NEW_DATA_NO_NBE_READ`; mixed-port same-address read-during-write is `DONT_CARE`. Simultaneous writes to the same address from both ports are undefined (no hardware arbitration; caller responsibility).

Back to [Register map](#register-map-summary).

## STATUS

Processing status register

Address offset: 0x0108

Reset value: 0x00000000

![status](md_img/status.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| -                | 31:2   | -               | 0x0000000  | Reserved |
| DONE             | 1      | ro              | 0x0        | Processing finished (cleared on next START) |
| BUSY             | 0      | ro              | 0x0        | Processing FSM is busy |

Back to [Register map](#register-map-summary).

## CHECKSUM

32-bit sum of processed words

Address offset: 0x010c

Reset value: 0x00000000

![checksum](md_img/checksum.svg)

| Name             | Bits   | Mode            | Reset      | Description |
| :---             | :---   | :---            | :---       | :---        |
| SUM              | 31:0   | ro              | 0x00000000 | Accumulated 32-bit checksum |

Back to [Register map](#register-map-summary).
