rotate_horizontal = true;

cross_section = false;

show_worm_thread = true;

$fn = 100;

d1_left = 20.0;

d2_neck = 22.0;

d3_m24 = 24.0;

d4_bearing = 25.0;

d5_collar = 32.0;

d6_worm_neck = 25.0;

d7_worm = 36.25;

d8_right_shoulder = 22.0;

d9_right_bearing = 15.0;

d10_m14 = 14.0;

total_length_target = 189.0;

l1_left = 40.0;

l23_total = 21.0;

l3_m24 = 14.0;

l4_bearing = 40.0;

l5_collar = 4.0;

l678_total = 60.0;

l6_worm_neck = 8.0;

l7_worm = 36.0;

l10_m14 = 14.0;

worm_module = 2.5;

worm_starts = 2;

worm_h = 5.6;

worm_alpha = 20.0;

worm_slices = 120;

ch_default = 1.0;

ch_worm = 2.5;

ch_m24 = 0.5;

grind_groove_w = 2.0;

grind_groove_d = 0.3;

groove_a_d = 11.8;

groove_a_w = 4.0;

kw1_width = 6.0;

kw1_depth = 3.5;

kw1_offset_right = 3.0;

kw2_width = 5.0;

kw2_depth = 4.0;

l2_neck = max(0.5, l23_total - l3_m24);
l8_right_shoulder = max(0.5, l678_total - l6_worm_neck - l7_worm);
l9_right_bearing = max(1.0, total_length_target - (l1_left + l23_total + l4_bearing + l5_collar + l678_total + l10_m14));

z0 = 0;
z1 = z0 + l1_left;
z2 = z1 + l2_neck;
z3 = z2 + l3_m24;
z4 = z3 + l4_bearing;
z5 = z4 + l5_collar;
z6 = z5 + l6_worm_neck;
z7 = z6 + l7_worm;
z8 = z7 + l8_right_shoulder;
z9 = z8 + l9_right_bearing;
z10 = z9 + l10_m14;

module step_cylinder(z_start, length, d, ch_left = 0, ch_right = 0) {
    r = d / 2;
    translate([0, 0, z_start])
    rotate_extrude()
    polygon(points = [
        [0, 0],
        [r - ch_left, 0],
        [r, ch_left],
        [r, length - ch_right],
        [r - ch_right, length],
        [0, length]
    ]);
}

module relief_groove(z_pos, d_shaft, width, depth) {
    if (width > 0 && depth > 0) {
        r_outer = d_shaft / 2 + 1.0;
        r_inner = d_shaft / 2 - depth;
        translate([0, 0, z_pos])
        difference() {
            cylinder(h = width, r = r_outer);
            translate([0, 0, -0.1])
            cylinder(h = width + 0.2, r = r_inner);
        }
    }
}

module keyway_slot(z_start, z_end, r_shaft, width, depth, open_left = false, open_right = false) {
    r_mill = width / 2;
    z_a = open_left ? z_start - r_mill : z_start + r_mill;
    z_b = open_right ? z_end + r_mill : z_end - r_mill;

    translate([0, r_shaft - depth, 0])
    hull() {
        translate([0, 0, z_a])
            rotate([-90, 0, 0])
            cylinder(h = depth + 2.0, r = r_mill);
        translate([0, 0, z_b])
            rotate([-90, 0, 0])
            cylinder(h = depth + 2.0, r = r_mill);
    }
}

module worm_gear_section(z_start, length, d_outer, h_tooth, m, z1, ch_end) {
    r_out = d_outer / 2;
    r_root = r_out - h_tooth;
    lead = PI * m * z1;
    turns = length / lead;

    translate([0, 0, z_start])
    intersection() {

        step_cylinder(0, length, d_outer, ch_end, ch_end);

        union() {

            cylinder(h = length, r = r_root);

            linear_extrude(height = length, twist = -turns * 360, slices = worm_slices, convexity = 10) {
                for (i = [0 : z1 - 1]) {
                    rotate([0, 0, i * (360 / z1)])
                    polygon(points = [
                        [r_root - 0.5, -m * 0.95],
                        [r_out + 0.5,  -m * 0.45],
                        [r_out + 0.5,   m * 0.45],
                        [r_root - 0.5,  m * 0.95]
                    ]);
                }
            }
        }
    }
}

module worm_shaft_assembly() {
    difference() {

        union() {

            step_cylinder(z0, l1_left, d1_left, ch_default, 0);

            step_cylinder(z1, l2_neck, d2_neck, ch_default, 0);

            step_cylinder(z2, l3_m24, d3_m24, ch_m24, ch_m24);

            step_cylinder(z3, l4_bearing, d4_bearing, ch_m24, 0);

            step_cylinder(z4, l5_collar, d5_collar, ch_default, ch_default);

            step_cylinder(z5, l6_worm_neck, d6_worm_neck, 0, 0);

            if (show_worm_thread) {
                worm_gear_section(z6, l7_worm, d7_worm, worm_h, worm_module, worm_starts, ch_worm);
            } else {
                step_cylinder(z6, l7_worm, d7_worm, ch_worm, ch_worm);
            }

            step_cylinder(z7, l8_right_shoulder, d8_right_shoulder, 0, ch_default);

            step_cylinder(z8, l9_right_bearing, d9_right_bearing, 0, 0);

            step_cylinder(z9, l10_m14, d10_m14, 0, ch_default);
        }

        keyway_slot(z0, z1 - kw1_offset_right, d1_left / 2, kw1_width, kw1_depth, open_left = true, open_right = false);

        keyway_slot(z2, z3, d3_m24 / 2, kw2_width, kw2_depth, open_left = true, open_right = false);

        relief_groove(z4 - grind_groove_w, d4_bearing, grind_groove_w, grind_groove_d);
        relief_groove(z8, d9_right_bearing, grind_groove_w, grind_groove_d);

        relief_groove(z9, d10_m14, groove_a_w, (d10_m14 - groove_a_d) / 2);
    }
}

difference() {
    if (rotate_horizontal) {
        rotate([0, 90, 0]) worm_shaft_assembly();
    } else {
        worm_shaft_assembly();
    }

    if (cross_section) {
        translate([-10, -100, -100])
            cube([z10 + 20, 100, 200]);
    }
}
