library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.env.all;

entity tb_simple_dsp is
end entity tb_simple_dsp;

architecture sim of tb_simple_dsp is

    constant CLK_PERIOD : time := 10 ns;
    constant ADDR_W     : integer := 16;

    -- Address map (matches regs.yaml)
    constant ADDR_CTRL     : natural := 16#0000#;
    constant ADDR_LEN      : natural := 16#0004#;
    constant ADDR_DATA_RAM : natural := 16#0100#;
    constant ADDR_STATUS   : natural := 16#0200#;
    constant ADDR_CHECKSUM : natural := 16#0204#;

    signal clk           : std_logic := '0';
    signal rst           : std_logic := '1';
    signal address       : std_logic_vector(ADDR_W - 1 downto 0) := (others => '0');
    signal read          : std_logic := '0';
    signal readdata      : std_logic_vector(31 downto 0);
    signal readdatavalid : std_logic;
    signal byteenable    : std_logic_vector(3 downto 0) := (others => '1');
    signal write         : std_logic := '0';
    signal writedata     : std_logic_vector(31 downto 0) := (others => '0');
    signal waitrequest   : std_logic;

begin

    clk <= not clk after CLK_PERIOD / 2;

    dut : entity work.simple_dsp
        generic map (
            ADDR_W        => ADDR_W,
            DATA_W        => 32,
            STRB_W        => 4,
            DEVICE_FAMILY => "Cyclone V"
        )
        port map (
            clk           => clk,
            rst           => rst,
            address       => address,
            read          => read,
            readdata      => readdata,
            readdatavalid => readdatavalid,
            byteenable    => byteenable,
            write         => write,
            writedata     => writedata,
            waitrequest   => waitrequest
        );

    p_stim : process

        procedure amm_write(
            constant byte_addr : in natural;
            constant data_val  : in std_logic_vector(31 downto 0);
            constant be_val    : in std_logic_vector(3 downto 0) := "1111"
        ) is
        begin
            address    <= std_logic_vector(to_unsigned(byte_addr, ADDR_W));
            writedata  <= data_val;
            byteenable <= be_val;
            write      <= '1';
            read       <= '0';
            loop
                wait until rising_edge(clk);
                exit when waitrequest = '0';
            end loop;
            write <= '0';
        end procedure;

        procedure amm_read(
            constant byte_addr : in  natural;
            variable data_out  : out std_logic_vector(31 downto 0)
        ) is
            variable watchdog : natural := 0;
        begin
            address    <= std_logic_vector(to_unsigned(byte_addr, ADDR_W));
            byteenable <= "1111";
            read       <= '1';
            write      <= '0';
            loop
                wait until rising_edge(clk);
                exit when waitrequest = '0';
            end loop;
            read <= '0';
            loop
                wait until rising_edge(clk);
                if readdatavalid = '1' then
                    data_out := readdata;
                    exit;
                end if;
                watchdog := watchdog + 1;
                assert watchdog < 32
                    report "Timeout waiting for readdatavalid"
                    severity failure;
            end loop;
        end procedure;

        type word_arr_t is array (0 to 7) of unsigned(31 downto 0);
        variable input_words : word_arr_t;
        variable exp_word    : unsigned(31 downto 0);
        variable exp_sum     : unsigned(31 downto 0) := (others => '0');
        variable rd          : std_logic_vector(31 downto 0);
        variable polls       : natural := 0;
        constant OFFSET_VAL  : natural := 5;

    begin
        -- Hold reset for 4 cycles
        rst <= '1';
        for i in 0 to 3 loop
            wait until rising_edge(clk);
        end loop;
        rst <= '0';
        wait until rising_edge(clk);

        -- 1. Check STATUS (after RAM) starts idle
        amm_read(ADDR_STATUS, rd);
        assert rd = x"00000000"
            report "Initial STATUS mismatch: got " & to_hstring(rd)
            severity failure;
        report "[1] Initial STATUS = 0x" & to_hstring(rd);

        -- 2. Program LEN (before RAM) = 8 words and verify readback
        amm_write(ADDR_LEN, std_logic_vector(to_unsigned(8, 32)));
        amm_read(ADDR_LEN, rd);
        assert rd = x"00000008"
            report "LEN readback mismatch: got " & to_hstring(rd)
            severity failure;
        report "[2] LEN programmed & verified = 0x" & to_hstring(rd);

        -- 3. Populate DATA_RAM[0..7] via Avalon-MM, plus a partial byte-enable write
        for i in 0 to 7 loop
            input_words(i) := to_unsigned((i + 1) * 16, 32); -- 0x10, 0x20, ..., 0x80
            amm_write(ADDR_DATA_RAM + i * 4, std_logic_vector(input_words(i)));
        end loop;
        -- Overwrite byte 1 of DATA_RAM[3] (0x010c) with 0xAB -> 0x0000AB40
        amm_write(ADDR_DATA_RAM + 3 * 4, x"0000AB00", "0010");
        input_words(3) := x"0000AB40";
        amm_read(ADDR_DATA_RAM + 3 * 4, rd);
        assert rd = x"0000AB40"
            report "Byte-enable RAM write mismatch: got " & to_hstring(rd)
            severity failure;
        report "[3] DATA_RAM[0..7] written; byte-enabled DATA_RAM[3] = 0x" & to_hstring(rd);

        -- 4. Verify unmapped gap addresses return read_filler (0xDEADBEEF)
        amm_read(16#00FC#, rd);
        assert rd = x"DEADBEEF"
            report "Unmapped pre-RAM read mismatch: got " & to_hstring(rd)
            severity failure;
        amm_read(16#0208#, rd);
        assert rd = x"DEADBEEF"
            report "Unmapped post-CSR read mismatch: got " & to_hstring(rd)
            severity failure;
        report "[4] Unmapped gap reads returned read_filler = 0x" & to_hstring(rd);

        -- 5. Start DSP via CTRL (OFFSET=5, START=1)
        amm_write(ADDR_CTRL, std_logic_vector(to_unsigned(OFFSET_VAL * 256 + 1, 32)));

        -- 6. Poll STATUS (after RAM) until DONE=1 (bit 1)
        polls := 0;
        loop
            amm_read(ADDR_STATUS, rd);
            exit when rd(1) = '1';
            polls := polls + 1;
            assert polls < 100
                report "Timeout waiting for STATUS.DONE"
                severity failure;
        end loop;
        assert rd(0) = '0'
            report "Expected STATUS.BUSY = 0 when DONE = 1"
            severity failure;
        report "[5] DSP finished after " & integer'image(polls) & " polls; STATUS = 0x" & to_hstring(rd);

        -- 7. Verify CTRL.START self-cleared while CTRL.OFFSET remained latched
        amm_read(ADDR_CTRL, rd);
        assert rd = x"00000500"
            report "CTRL readback mismatch (START should self-clear): got " & to_hstring(rd)
            severity failure;
        report "[6] CTRL after run = 0x" & to_hstring(rd);

        -- 8. Verify every word in DATA_RAM was incremented by OFFSET and check CHECKSUM (after RAM)
        exp_sum := (others => '0');
        for i in 0 to 7 loop
            exp_word := input_words(i) + to_unsigned(OFFSET_VAL, 32);
            exp_sum  := exp_sum + exp_word;
            amm_read(ADDR_DATA_RAM + i * 4, rd);
            assert unsigned(rd) = exp_word
                report "DATA_RAM[" & integer'image(i) & "] mismatch: expected 0x" &
                       to_hstring(exp_word) & ", got 0x" & to_hstring(rd)
                severity failure;
        end loop;
        report "[7] All 8 processed DATA_RAM words verified!";

        amm_read(ADDR_CHECKSUM, rd);
        assert unsigned(rd) = exp_sum
            report "CHECKSUM mismatch: expected 0x" & to_hstring(exp_sum) &
                   ", got 0x" & to_hstring(rd)
            severity failure;
        report "[8] CHECKSUM = 0x" & to_hstring(rd) & " (matches expected 0x" & to_hstring(exp_sum) & ")";

        report "=== ALL CHECKS PASSED ===" severity note;
        stop;
    end process p_stim;

end architecture sim;
