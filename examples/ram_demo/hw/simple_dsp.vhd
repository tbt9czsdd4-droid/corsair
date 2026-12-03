library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

-- Simple DSP wrapper around the Corsair-generated register map + TDP RAM.
-- When software pulses CTRL.START, the fabric FSM reads LEN.COUNT words from
-- DATA_RAM via Port B, adds CTRL.OFFSET to each word in place, accumulates
-- the 32-bit CHECKSUM, and asserts STATUS.DONE.
entity simple_dsp is
    generic (
        ADDR_W        : integer := 16;
        DATA_W        : integer := 32;
        STRB_W        : integer := 4;
        DEVICE_FAMILY : string  := "Cyclone V"
    );
    port (
        clk           : in  std_logic;
        rst           : in  std_logic;
        -- Avalon-MM slave interface
        address       : in  std_logic_vector(ADDR_W - 1 downto 0);
        read          : in  std_logic;
        readdata      : out std_logic_vector(DATA_W - 1 downto 0);
        readdatavalid : out std_logic;
        byteenable    : in  std_logic_vector(STRB_W - 1 downto 0);
        write         : in  std_logic;
        writedata     : in  std_logic_vector(DATA_W - 1 downto 0);
        waitrequest   : out std_logic
    );
end entity simple_dsp;

architecture rtl of simple_dsp is

    type state_t is (ST_IDLE, ST_READ_REQ, ST_READ_CAP, ST_WRITE);

    signal state      : state_t := ST_IDLE;
    signal idx_reg    : unsigned(5 downto 0)  := (others => '0');
    signal count_reg  : unsigned(6 downto 0)  := (others => '0');
    signal offset_reg : unsigned(7 downto 0)  := (others => '0');
    signal wdata_reg  : unsigned(31 downto 0) := (others => '0');
    signal sum_reg    : unsigned(31 downto 0) := (others => '0');
    signal busy_reg   : std_logic := '0';
    signal done_reg   : std_logic := '0';

    -- Corsair CSR signals
    signal csr_ctrl_start  : std_logic;
    signal csr_ctrl_offset : std_logic_vector(7 downto 0);
    signal csr_len_count   : std_logic_vector(6 downto 0);

    -- Corsair DATA_RAM Port B signals
    signal ram_addr  : std_logic_vector(5 downto 0);
    signal ram_wdata : std_logic_vector(31 downto 0);
    signal ram_rdata : std_logic_vector(31 downto 0);
    signal ram_we    : std_logic;

begin

    u_regs : entity work.regs
        generic map (
            ADDR_W        => ADDR_W,
            DATA_W        => DATA_W,
            STRB_W        => STRB_W,
            DEVICE_FAMILY => DEVICE_FAMILY
        )
        port map (
            clk                 => clk,
            rst                 => rst,
            -- Registers before RAM
            csr_ctrl_start_out  => csr_ctrl_start,
            csr_ctrl_offset_out => csr_ctrl_offset,
            csr_len_count_out   => csr_len_count,
            -- Registers after RAM
            csr_status_busy_in  => busy_reg,
            csr_status_done_in  => done_reg,
            csr_checksum_sum_in => std_logic_vector(sum_reg),
            -- DATA_RAM Port B (FPGA fabric side)
            ram_data_ram_addr   => ram_addr,
            ram_data_ram_wdata  => ram_wdata,
            ram_data_ram_rdata  => ram_rdata,
            ram_data_ram_we     => ram_we,
            -- Avalon-MM slave
            address             => address,
            read                => read,
            readdata            => readdata,
            readdatavalid       => readdatavalid,
            byteenable          => byteenable,
            write               => write,
            writedata           => writedata,
            waitrequest         => waitrequest
        );

    ram_addr  <= std_logic_vector(idx_reg);
    ram_wdata <= std_logic_vector(wdata_reg);
    ram_we    <= '1' when (state = ST_WRITE) else '0';

    p_fsm : process (clk)
        variable next_word : unsigned(31 downto 0);
    begin
        if rising_edge(clk) then
            if rst = '1' then
                state      <= ST_IDLE;
                idx_reg    <= (others => '0');
                count_reg  <= (others => '0');
                offset_reg <= (others => '0');
                wdata_reg  <= (others => '0');
                sum_reg    <= (others => '0');
                busy_reg   <= '0';
                done_reg   <= '0';
            else
                case state is
                    when ST_IDLE =>
                        if csr_ctrl_start = '1' then
                            count_reg  <= unsigned(csr_len_count);
                            offset_reg <= unsigned(csr_ctrl_offset);
                            idx_reg    <= (others => '0');
                            sum_reg    <= (others => '0');
                            if unsigned(csr_len_count) = 0 then
                                busy_reg <= '0';
                                done_reg <= '1';
                            else
                                busy_reg <= '1';
                                done_reg <= '0';
                                state    <= ST_READ_REQ;
                            end if;
                        end if;

                    when ST_READ_REQ =>
                        -- Port B latches ram_addr on this clock edge (1-cycle read latency)
                        state <= ST_READ_CAP;

                    when ST_READ_CAP =>
                        -- ram_rdata now holds DATA_RAM[idx_reg]
                        next_word := unsigned(ram_rdata) + resize(offset_reg, 32);
                        wdata_reg <= next_word;
                        state     <= ST_WRITE;

                    when ST_WRITE =>
                        -- Port B writes wdata_reg back to DATA_RAM[idx_reg] on this clock edge
                        sum_reg <= sum_reg + wdata_reg;
                        if resize(idx_reg, 7) + 1 >= count_reg then
                            busy_reg <= '0';
                            done_reg <= '1';
                            state    <= ST_IDLE;
                        else
                            idx_reg <= idx_reg + 1;
                            state   <= ST_READ_REQ;
                        end if;
                end case;
            end if;
        end if;
    end process p_fsm;

end architecture rtl;
