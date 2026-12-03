-- Standalone multi-instance top-level wrapper for Cyclone V Quartus synthesis
-- verification of standalone_tdp_ram (depths 1024, 300, and 1).

library ieee;
use ieee.std_logic_1164.all;

entity standalone_ram_top is
    port (
        clk : in std_logic;

        -- u_ram1: DEPTH = 1024 (ADDR_W = 10)
        ram1_a_addr    : in  std_logic_vector(9 downto 0);
        ram1_a_wdata   : in  std_logic_vector(31 downto 0);
        ram1_a_byteena : in  std_logic_vector(3 downto 0);
        ram1_a_we      : in  std_logic;
        ram1_a_rdata   : out std_logic_vector(31 downto 0);
        ram1_b_addr    : in  std_logic_vector(9 downto 0);
        ram1_b_wdata   : in  std_logic_vector(31 downto 0);
        ram1_b_we      : in  std_logic;
        ram1_b_rdata   : out std_logic_vector(31 downto 0);

        -- u_ram2: DEPTH = 300 (ADDR_W = 9, non-power-of-two)
        ram2_a_addr    : in  std_logic_vector(8 downto 0);
        ram2_a_wdata   : in  std_logic_vector(31 downto 0);
        ram2_a_byteena : in  std_logic_vector(3 downto 0);
        ram2_a_we      : in  std_logic;
        ram2_a_rdata   : out std_logic_vector(31 downto 0);
        ram2_b_addr    : in  std_logic_vector(8 downto 0);
        ram2_b_wdata   : in  std_logic_vector(31 downto 0);
        ram2_b_we      : in  std_logic;
        ram2_b_rdata   : out std_logic_vector(31 downto 0);

        -- u_ram3: DEPTH = 1 (ADDR_W = 1, minimum depth)
        ram3_a_addr    : in  std_logic_vector(0 downto 0);
        ram3_a_wdata   : in  std_logic_vector(31 downto 0);
        ram3_a_byteena : in  std_logic_vector(3 downto 0);
        ram3_a_we      : in  std_logic;
        ram3_a_rdata   : out std_logic_vector(31 downto 0);
        ram3_b_addr    : in  std_logic_vector(0 downto 0);
        ram3_b_wdata   : in  std_logic_vector(31 downto 0);
        ram3_b_we      : in  std_logic;
        ram3_b_rdata   : out std_logic_vector(31 downto 0)
    );
end entity standalone_ram_top;

architecture rtl of standalone_ram_top is
begin

    u_ram1 : entity work.standalone_tdp_ram
        generic map (
            ADDR_W        => 10,
            DEPTH         => 1024,
            DEVICE_FAMILY => "Cyclone V"
        )
        port map (
            clk       => clk,
            a_addr    => ram1_a_addr,
            a_wdata   => ram1_a_wdata,
            a_byteena => ram1_a_byteena,
            a_we      => ram1_a_we,
            a_rdata   => ram1_a_rdata,
            b_addr    => ram1_b_addr,
            b_wdata   => ram1_b_wdata,
            b_we      => ram1_b_we,
            b_rdata   => ram1_b_rdata
        );

    u_ram2 : entity work.standalone_tdp_ram
        generic map (
            ADDR_W        => 9,
            DEPTH         => 300,
            DEVICE_FAMILY => "Cyclone V"
        )
        port map (
            clk       => clk,
            a_addr    => ram2_a_addr,
            a_wdata   => ram2_a_wdata,
            a_byteena => ram2_a_byteena,
            a_we      => ram2_a_we,
            a_rdata   => ram2_a_rdata,
            b_addr    => ram2_b_addr,
            b_wdata   => ram2_b_wdata,
            b_we      => ram2_b_we,
            b_rdata   => ram2_b_rdata
        );

    u_ram3 : entity work.standalone_tdp_ram
        generic map (
            ADDR_W        => 1,
            DEPTH         => 1,
            DEVICE_FAMILY => "Cyclone V"
        )
        port map (
            clk       => clk,
            a_addr    => ram3_a_addr,
            a_wdata   => ram3_a_wdata,
            a_byteena => ram3_a_byteena,
            a_we      => ram3_a_we,
            a_rdata   => ram3_a_rdata,
            b_addr    => ram3_b_addr,
            b_wdata   => ram3_b_wdata,
            b_we      => ram3_b_we,
            b_rdata   => ram3_b_rdata
        );

end architecture rtl;
