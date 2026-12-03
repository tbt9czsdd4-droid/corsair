-- Standalone true dual-port 32-bit Altera RAM wrapper using altsyncram.
-- Matches the approved Corsair RAM generic and port map (PLAN.md Section 3.2).

library ieee;
use ieee.std_logic_1164.all;

library altera_mf;
use altera_mf.altera_mf_components.all;

entity standalone_tdp_ram is
    generic (
        ADDR_W        : positive := 10;
        DEPTH         : positive := 1024;
        DEVICE_FAMILY : string   := "Cyclone V"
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
end entity standalone_tdp_ram;

architecture rtl of standalone_tdp_ram is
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
