# Reusable Quartus Prime CLI project setup script.
# Usage:
#   quartus_sh -t setup_project.tcl <project_name> <top_entity> <family> \
#       <preferred_part> <sdc_file> <virtual_pins_csv> <vhdl_file1> [vhdl_file2 ...]

load_package project
load_package device

if {$argc < 7} {
    post_message -type error "Usage: setup_project.tcl <project_name> <top_entity> <family> <preferred_part> <sdc_file> <virtual_pins_csv> <vhdl_file1> ..."
    qexit -error
}

set project_name     [lindex $argv 0]
set top_entity       [lindex $argv 1]
set family           [lindex $argv 2]
set preferred_part   [lindex $argv 3]
set sdc_file         [lindex $argv 4]
set virtual_pins_csv [lindex $argv 5]
set vhdl_files       [lrange $argv 6 end]

set available_parts [get_part_list -family $family]
if {[llength $available_parts] == 0} {
    post_message -type error "No installed Quartus parts found for family '$family'."
    qexit -error
}

if {[lsearch -exact $available_parts $preferred_part] >= 0} {
    set selected_part $preferred_part
} else {
    set selected_part [lindex $available_parts 0]
}

puts "CORSAIR_QUARTUS_FAMILY=$family"
puts "CORSAIR_QUARTUS_DEVICE=$selected_part"

project_new $project_name -overwrite

set_global_assignment -name FAMILY $family
set_global_assignment -name DEVICE $selected_part
set_global_assignment -name TOP_LEVEL_ENTITY $top_entity
set_global_assignment -name VHDL_INPUT_VERSION VHDL_2008
set_global_assignment -name NUM_PARALLEL_PROCESSORS 2
set_global_assignment -name SDC_FILE $sdc_file

foreach vhdl_file $vhdl_files {
    set_global_assignment -name VHDL_FILE $vhdl_file
}

if {$virtual_pins_csv ne "" && $virtual_pins_csv ne "NONE"} {
    foreach pin_target [split $virtual_pins_csv ","] {
        set pin_trimmed [string trim $pin_target]
        if {$pin_trimmed ne ""} {
            set_instance_assignment -name VIRTUAL_PIN ON -to $pin_trimmed
        }
    }
}

export_assignments
project_close
