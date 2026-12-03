


-- Created with Corsair vgit-latest
library ieee;
use ieee.std_logic_1164.all;

library altera_mf;
use altera_mf.altera_mf_components.all;

entity regs_tdp_ram is
    generic (
        ADDR_W        : positive;
        DEPTH         : positive;
        DEVICE_FAMILY : string := "Cyclone V"
    );
    port (
        clk       : in  std_logic;
        -- Port A: 32-bit R/W with 4-bit byte enables
        a_addr    : in  std_logic_vector(ADDR_W - 1 downto 0);
        a_wdata   : in  std_logic_vector(31 downto 0);
        a_byteena : in  std_logic_vector(3 downto 0);
        a_we      : in  std_logic;
        a_rdata   : out std_logic_vector(31 downto 0);
        -- Port B: 32-bit full-word R/W
        b_addr    : in  std_logic_vector(ADDR_W - 1 downto 0);
        b_wdata   : in  std_logic_vector(31 downto 0);
        b_we      : in  std_logic;
        b_rdata   : out std_logic_vector(31 downto 0)
    );
end entity regs_tdp_ram;

architecture rtl of regs_tdp_ram is
begin

    u_ram : altsyncram
        generic map (
            operation_mode                     => "BIDIR_DUAL_PORT",
            -- Port A: Avalon-MM software side (32-bit R/W + 4 byte enables)
            width_a                            => 32,
            widthad_a                          => ADDR_W,
            numwords_a                         => DEPTH,
            width_byteena_a                    => 4,
            outdata_reg_a                      => "UNREGISTERED",
            -- Port B: FPGA fabric side (32-bit full-word R/W, clocked by CLOCK0)
            width_b                            => 32,
            widthad_b                          => ADDR_W,
            numwords_b                         => DEPTH,
            width_byteena_b                    => 1,
            address_reg_b                      => "CLOCK0",
            indata_reg_b                       => "CLOCK0",
            wrcontrol_wraddress_reg_b          => "CLOCK0",
            rdcontrol_reg_b                    => "CLOCK0",
            byteena_reg_b                      => "CLOCK0",
            outdata_reg_b                      => "UNREGISTERED",
            -- Byte-enable & clock-enable configuration
            byte_size                          => 8,
            clock_enable_input_a               => "BYPASS",
            clock_enable_output_a              => "BYPASS",
            clock_enable_input_b               => "BYPASS",
            clock_enable_output_b              => "BYPASS",
            -- Read-during-write & memory implementation
            read_during_write_mode_port_a      => "NEW_DATA_NO_NBE_READ",
            read_during_write_mode_port_b      => "NEW_DATA_NO_NBE_READ",
            read_during_write_mode_mixed_ports => "DONT_CARE",
            power_up_uninitialized             => "FALSE",
            ram_block_type                     => "AUTO",
            intended_device_family             => DEVICE_FAMILY
        )
        port map (
            clock0    => clk,
            address_a => a_addr,
            data_a    => a_wdata,
            byteena_a => a_byteena,
            wren_a    => a_we,
            q_a       => a_rdata,
            address_b => b_addr,
            data_b    => b_wdata,
            wren_b    => b_we,
            q_b       => b_rdata
        );

end architecture rtl;
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity regs is
generic(
    ADDR_W : integer := 16;
    DATA_W : integer := 32;
    STRB_W : integer := 4;
    DEVICE_FAMILY : string := "Cyclone V"
);
port(
    clk    : in std_logic;
    rst    : in std_logic;
    -- CTRL.START
    csr_ctrl_start_out : out std_logic;
    -- CTRL.OFFSET
    csr_ctrl_offset_out : out std_logic_vector(7 downto 0);

    -- LEN.COUNT
    csr_len_count_out : out std_logic_vector(6 downto 0);

    -- STATUS.BUSY
    csr_status_busy_in : in std_logic;
    -- STATUS.DONE
    csr_status_done_in : in std_logic;

    -- CHECKSUM.SUM
    csr_checksum_sum_in : in std_logic_vector(31 downto 0);

    -- RAM: DATA_RAM (depth = 64 words, 0x100..0x1ff)
    ram_data_ram_addr  : in  std_logic_vector(5 downto 0);
    ram_data_ram_wdata : in  std_logic_vector(31 downto 0);
    ram_data_ram_rdata : out std_logic_vector(31 downto 0);
    ram_data_ram_we    : in  std_logic;

    -- Avalon-MM
    address       : in  std_logic_vector(ADDR_W-1 downto 0);
    read          : in  std_logic;
    readdata      : out std_logic_vector(DATA_W-1 downto 0);
    readdatavalid : out std_logic;
    byteenable    : in  std_logic_vector(STRB_W-1 downto 0);
    write         : in  std_logic;
    writedata     : in  std_logic_vector(DATA_W-1 downto 0);
    waitrequest   : out std_logic

);
end entity;

architecture rtl of regs is

signal wready        : std_logic;
signal waddr         : std_logic_vector(ADDR_W-1 downto 0);
signal wdata         : std_logic_vector(DATA_W-1 downto 0);
signal wen           : std_logic;
signal wstrb         : std_logic_vector(STRB_W-1 downto 0);
signal rdata         : std_logic_vector(DATA_W-1 downto 0);
signal rvalid        : std_logic;
signal raddr         : std_logic_vector(ADDR_W-1 downto 0);
signal ren           : std_logic;

-- Unified Avalon-MM RAM/CSR controller
signal rd_busy_ff    : std_logic;
signal rd_is_ram_ff  : std_logic;
signal rd_ram_sel_ff : std_logic_vector(0 downto 0);
signal ram_rvalid_ff : std_logic;
signal rd_addr_ff    : std_logic_vector(ADDR_W-1 downto 0);
signal ram_hits_vec  : std_logic_vector(0 downto 0);
signal any_ram_hit   : std_logic;
signal rd_accept     : std_logic;
signal ram_data_ram_hit     : std_logic;
signal ram_data_ram_a_addr  : std_logic_vector(5 downto 0);
signal ram_data_ram_a_we    : std_logic;
signal ram_data_ram_a_rdata : std_logic_vector(31 downto 0);

signal csr_ctrl_rdata : std_logic_vector(31 downto 0);
signal csr_ctrl_wen : std_logic;
signal csr_ctrl_ren : std_logic;
signal csr_ctrl_ren_ff : std_logic;
signal csr_ctrl_start_ff : std_logic;
signal csr_ctrl_offset_ff : std_logic_vector(7 downto 0);

signal csr_len_rdata : std_logic_vector(31 downto 0);
signal csr_len_wen : std_logic;
signal csr_len_ren : std_logic;
signal csr_len_ren_ff : std_logic;
signal csr_len_count_ff : std_logic_vector(6 downto 0);

signal csr_status_rdata : std_logic_vector(31 downto 0);
signal csr_status_ren : std_logic;
signal csr_status_ren_ff : std_logic;
signal csr_status_busy_ff : std_logic;
signal csr_status_done_ff : std_logic;

signal csr_checksum_rdata : std_logic_vector(31 downto 0);
signal csr_checksum_ren : std_logic;
signal csr_checksum_ren_ff : std_logic;
signal csr_checksum_sum_ff : std_logic_vector(31 downto 0);

signal rdata_ff : std_logic_vector(31 downto 0);
signal rvalid_ff : std_logic;
begin

--------------------------------------------------------------------------------
-- RAM address decoders and Port A/B wrapper instances
--------------------------------------------------------------------------------
-- RAM: [0x100..0x1ff] - DATA_RAM - Shared 64-word (256-byte) data buffer
ram_data_ram_hit <= '1' when (
    address(1 downto 0) = "00" and
    unsigned(address(ADDR_W - 1 downto 2)) >= to_unsigned(64, ADDR_W - 2) and
    unsigned(address(ADDR_W - 1 downto 2)) <= to_unsigned(127, ADDR_W - 2)
) else '0';
ram_data_ram_a_addr <= std_logic_vector(resize(
    unsigned(address(ADDR_W - 1 downto 2)) - to_unsigned(64, ADDR_W - 2),
    6
)) when (ram_data_ram_hit = '1') else (others => '0');
ram_data_ram_a_we <= '1' when (write = '1' and rd_busy_ff = '0' and rst = '0' and ram_data_ram_hit = '1') else '0';
ram_hits_vec(0) <= ram_data_ram_hit;

u_ram_data_ram : entity work.regs_tdp_ram
    generic map (
        ADDR_W        => 6,
        DEPTH         => 64,
        DEVICE_FAMILY => DEVICE_FAMILY
    )
    port map (
        clk       => clk,
        a_addr    => ram_data_ram_a_addr,
        a_wdata   => writedata,
        a_byteena => byteenable,
        a_we      => ram_data_ram_a_we,
        a_rdata   => ram_data_ram_a_rdata,
        b_addr    => ram_data_ram_addr,
        b_wdata   => ram_data_ram_wdata,
        b_we      => ram_data_ram_we,
        b_rdata   => ram_data_ram_rdata
    );

--------------------------------------------------------------------------------
-- Unified Avalon-MM RAM/CSR controller
--------------------------------------------------------------------------------
any_ram_hit <= ram_data_ram_hit;
rd_accept   <= '1' when (read = '1' and rd_busy_ff = '0' and rst = '0') else '0';

wen   <= '1' when (write = '1' and rd_busy_ff = '0' and rst = '0' and any_ram_hit = '0') else '0';
waddr <= address;
wdata <= writedata;
wstrb <= byteenable;

waitrequest <= '1' when (rd_busy_ff = '1' or rst = '1' or (write = '1' and any_ram_hit = '0' and wready = '0')) else '0';

ren   <= '1' when ((rd_accept = '1' and any_ram_hit = '0') or (rd_busy_ff = '1' and rd_is_ram_ff = '0')) else '0';
raddr <= address when (rd_accept = '1') else rd_addr_ff;

process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    rd_busy_ff    <= '0';
    rd_is_ram_ff  <= '0';
    rd_ram_sel_ff <= (others => '0');
    ram_rvalid_ff <= '0';
    rd_addr_ff    <= (others => '0');
else
    if (rd_busy_ff = '0') then
        if (read = '1') then
            rd_busy_ff    <= '1';
            rd_is_ram_ff  <= any_ram_hit;
            rd_ram_sel_ff <= ram_hits_vec;
            ram_rvalid_ff <= any_ram_hit;
            rd_addr_ff    <= address;
        end if;
    else
        if (rd_is_ram_ff = '1') then
            ram_rvalid_ff <= '0';
            rd_busy_ff    <= '0';
            rd_is_ram_ff  <= '0';
        elsif (rvalid = '1') then
            rd_busy_ff    <= '0';
        end if;
    end if;
end if;
end if;
end process;


readdatavalid <= '0' when (rst = '1') else
                 ram_rvalid_ff when (rd_is_ram_ff = '1') else
                 rvalid;

process (rd_is_ram_ff, rd_ram_sel_ff, rdata, ram_data_ram_a_rdata)
begin
    readdata <= rdata;
    if (rd_is_ram_ff = '1') then
if (rd_ram_sel_ff(0) = '1') then
            readdata <= ram_data_ram_a_rdata;
        end if;
    end if;
end process;

--------------------------------------------------------------------------------
-- CSR:
-- [0x0] - CTRL - Control register
--------------------------------------------------------------------------------
csr_ctrl_rdata(7 downto 1) <= (others => '0');
csr_ctrl_rdata(31 downto 16) <= (others => '0');

csr_ctrl_wen <= wen when (waddr = std_logic_vector(to_unsigned(0, ADDR_W))) else '0'; -- 0x0

csr_ctrl_ren <= ren when (raddr = std_logic_vector(to_unsigned(0, ADDR_W))) else '0'; -- 0x0
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_ctrl_ren_ff <= '0'; -- 0x0
else
        csr_ctrl_ren_ff <= csr_ctrl_ren and (not rvalid);
end if;
end if;
end process;

-----------------------
-- Bit field:
-- CTRL(0) - START - Pulse 1 to start processing DATA_RAM
-- access: wosc, hardware: o
-----------------------

csr_ctrl_rdata(0) <= '0';

csr_ctrl_start_out <= csr_ctrl_start_ff;

process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_ctrl_start_ff <= '0'; -- 0x0
else
        if (csr_ctrl_wen = '1') then
            if (wstrb(0) = '1') then
                csr_ctrl_start_ff <= wdata(0);
            end if;
        else
            csr_ctrl_start_ff <= '0';
        end if;
end if;
end if;
end process;



-----------------------
-- Bit field:
-- CTRL(15 downto 8) - OFFSET - Constant offset added to each DATA_RAM word
-- access: rw, hardware: o
-----------------------

csr_ctrl_rdata(15 downto 8) <= csr_ctrl_offset_ff;

csr_ctrl_offset_out <= csr_ctrl_offset_ff;

process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_ctrl_offset_ff <= "00000000"; -- 0x0
else
        if (csr_ctrl_wen = '1') then
            if (wstrb(1) = '1') then
                csr_ctrl_offset_ff(7 downto 0) <= wdata(15 downto 8);
            end if;
        else
            csr_ctrl_offset_ff <= csr_ctrl_offset_ff;
        end if;
end if;
end if;
end process;



--------------------------------------------------------------------------------
-- CSR:
-- [0x4] - LEN - Transfer length register
--------------------------------------------------------------------------------
csr_len_rdata(31 downto 7) <= (others => '0');

csr_len_wen <= wen when (waddr = std_logic_vector(to_unsigned(4, ADDR_W))) else '0'; -- 0x4

csr_len_ren <= ren when (raddr = std_logic_vector(to_unsigned(4, ADDR_W))) else '0'; -- 0x4
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_len_ren_ff <= '0'; -- 0x0
else
        csr_len_ren_ff <= csr_len_ren and (not rvalid);
end if;
end if;
end process;

-----------------------
-- Bit field:
-- LEN(6 downto 0) - COUNT - Number of 32-bit words to process (1..64)
-- access: rw, hardware: o
-----------------------

csr_len_rdata(6 downto 0) <= csr_len_count_ff;

csr_len_count_out <= csr_len_count_ff;

process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_len_count_ff <= "0000000"; -- 0x0
else
        if (csr_len_wen = '1') then
            if (wstrb(0) = '1') then
                csr_len_count_ff(6 downto 0) <= wdata(6 downto 0);
            end if;
        else
            csr_len_count_ff <= csr_len_count_ff;
        end if;
end if;
end if;
end process;



--------------------------------------------------------------------------------
-- CSR:
-- [0x200] - STATUS - Processing status register
--------------------------------------------------------------------------------
csr_status_rdata(31 downto 2) <= (others => '0');


csr_status_ren <= ren when (raddr = std_logic_vector(to_unsigned(512, ADDR_W))) else '0'; -- 0x200
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_status_ren_ff <= '0'; -- 0x0
else
        csr_status_ren_ff <= csr_status_ren and (not rvalid);
end if;
end if;
end process;

-----------------------
-- Bit field:
-- STATUS(0) - BUSY - Processing FSM is busy
-- access: ro, hardware: i
-----------------------

csr_status_rdata(0) <= csr_status_busy_ff;


process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_status_busy_ff <= '0'; -- 0x0
else
            csr_status_busy_ff <= csr_status_busy_in;
end if;
end if;
end process;



-----------------------
-- Bit field:
-- STATUS(1) - DONE - Processing finished (cleared on next START)
-- access: ro, hardware: i
-----------------------

csr_status_rdata(1) <= csr_status_done_ff;


process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_status_done_ff <= '0'; -- 0x0
else
            csr_status_done_ff <= csr_status_done_in;
end if;
end if;
end process;



--------------------------------------------------------------------------------
-- CSR:
-- [0x204] - CHECKSUM - 32-bit sum of processed words
--------------------------------------------------------------------------------


csr_checksum_ren <= ren when (raddr = std_logic_vector(to_unsigned(516, ADDR_W))) else '0'; -- 0x204
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_checksum_ren_ff <= '0'; -- 0x0
else
        csr_checksum_ren_ff <= csr_checksum_ren and (not rvalid);
end if;
end if;
end process;

-----------------------
-- Bit field:
-- CHECKSUM(31 downto 0) - SUM - Accumulated 32-bit checksum
-- access: ro, hardware: i
-----------------------

csr_checksum_rdata(31 downto 0) <= csr_checksum_sum_ff;


process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    csr_checksum_sum_ff <= "00000000000000000000000000000000"; -- 0x0
else
            csr_checksum_sum_ff <= csr_checksum_sum_in;
end if;
end if;
end process;



--------------------------------------------------------------------------------
-- Write ready
--------------------------------------------------------------------------------
wready <= '1';

--------------------------------------------------------------------------------
-- Read address decoder
--------------------------------------------------------------------------------
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    rdata_ff <= "11011110101011011011111011101111"; -- 0xdeadbeef
else
    if (ren = '1') then
        if raddr = std_logic_vector(to_unsigned(0, ADDR_W)) then -- 0x0
            rdata_ff <= csr_ctrl_rdata;
        elsif raddr = std_logic_vector(to_unsigned(4, ADDR_W)) then -- 0x4
            rdata_ff <= csr_len_rdata;
        elsif raddr = std_logic_vector(to_unsigned(512, ADDR_W)) then -- 0x200
            rdata_ff <= csr_status_rdata;
        elsif raddr = std_logic_vector(to_unsigned(516, ADDR_W)) then -- 0x204
            rdata_ff <= csr_checksum_rdata;
        else 
            rdata_ff <= "11011110101011011011111011101111"; -- 0xdeadbeef
        end if;
    else
        rdata_ff <= "11011110101011011011111011101111"; -- 0xdeadbeef
    end if;
end if;
end if;
end process;

rdata <= rdata_ff;

--------------------------------------------------------------------------------
-- Read data valid
--------------------------------------------------------------------------------
process (clk) begin
if rising_edge(clk) then
if (rst = '1') then
    rvalid_ff <= '0'; -- 0x0
else
    if ((ren = '1') and (rvalid = '1')) then
        rvalid_ff <= '0';
    elsif (ren = '1') then
        rvalid_ff <= '1';
    end if;
end if;
end if;
end process;


rvalid <= rvalid_ff;

end architecture;