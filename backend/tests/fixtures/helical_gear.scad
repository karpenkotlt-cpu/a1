$fn = 90;
cutaway_section = false;
extrude_slices  = 24;

m_n        = 2.0;
z          = 110;
beta       = 11 + 52/60 + 59/3600;
alpha_n    = 20.0;
x_shift    = 0.0;
d_pitch    = 224.818;
d_a        = 228.82;
b_rim      = 45.0;

m_t        = m_n / cos(beta);
alpha_t    = atan(tan(alpha_n)/cos(beta));
d_f        = d_pitch - 2.5 * m_n;
d_b        = d_pitch * cos(alpha_t);

twist_angle = -(b_rim * tan(beta) * 360) / (PI * d_pitch);

d_rim_in   = 202.0;
d_web_hole = 145.0;
d_hole     = 29.0;
n_holes    = 4;
b_web      = 11.0;

d_hub_out  = 88.0;
d_bore     = 55.0;
b_hub      = 66.0;

key_w      = 16.0;
key_total  = 59.3;
key_r_max  = 0.4;

r_fillet   = 5.0;
ch_rim     = 1.0;
ch_hub_od  = 2.5;
ch_bore    = 3.0;

function polar_to_xy(r, ang) = [r * cos(ang), r * sin(ang)];

function inv_deg(a) = (tan(a) - (a * PI / 180)) * 180 / PI;

function alpha_at_r(r, rb) = (r <= rb) ? 0 : acos(rb / r);

function tooth_2d_points() =
    let(
        r_f = d_f / 2,
        r_b = d_b / 2,
        r_p = d_pitch / 2,
        r_a = d_a / 2,

        half_thick_deg = (90 / z) + (360 * x_shift * tan(alpha_n)) / (PI * z),

        base_half_ang = half_thick_deg + inv_deg(alpha_t),
        steps = 8,
        r_start = max(r_f, r_b),

        right_flank = [
            for (i = [0 : steps])
                let(
                    r = r_start + (r_a - r_start) * (i / steps),
                    a_r = alpha_at_r(r, r_b),
                    ang = base_half_ang - inv_deg(a_r)
                )
                polar_to_xy(r, -ang)
        ],

        left_flank = [
            for (i = [steps : -1 : 0])
                let(
                    r = r_start + (r_a - r_start) * (i / steps),
                    a_r = alpha_at_r(r, r_b),
                    ang = base_half_ang - inv_deg(a_r)
                )
                polar_to_xy(r, ang)
        ],

        root_right = [polar_to_xy(r_f - 0.2, -base_half_ang)],
        root_left  = [polar_to_xy(r_f - 0.2,  base_half_ang)]
    )
    concat(root_right, right_flank, left_flank, root_left);

module gear_2d_profile() {
    union() {
        circle(d = d_f);
        for (i = [0 : z - 1]) {
            rotate([0, 0, i * (360 / z)])
                polygon(points = tooth_2d_points());
        }
    }
}

module body_axial_cross_section_2d() {
    r_bore   = d_bore / 2;
    r_hub    = d_hub_out / 2;
    r_rim_in = d_rim_in / 2;
    r_rim_f  = d_f / 2 + 0.5;

    z_hub    = b_hub / 2;
    z_rim    = b_rim / 2;
    z_web    = b_web / 2;

    difference() {

        union() {

            translate([r_bore, -z_hub])
                square([r_hub - r_bore, b_hub]);

            translate([r_hub - 1, -z_web])
                square([r_rim_in - r_hub + 2, b_web]);

            translate([r_rim_in, -z_rim])
                square([r_rim_f - r_rim_in, b_rim]);

            for (sz = [-1, 1]) {

                translate([r_hub, sz * z_web])
                    difference() {
                        translate([0, sz > 0 ? 0 : -r_fillet])
                            square([r_fillet, r_fillet]);
                        translate([r_fillet, sz * r_fillet])
                            circle(r = r_fillet);
                    }

                translate([r_rim_in, sz * z_web])
                    difference() {
                        translate([-r_fillet, sz > 0 ? 0 : -r_fillet])
                            square([r_fillet, r_fillet]);
                        translate([-r_fillet, sz * r_fillet])
                            circle(r = r_fillet);
                    }
            }
        }

        for (sz = [-1, 1]) {

            polygon([
                [r_bore - 0.1, sz * (z_hub + 0.1)],
                [r_bore + ch_bore, sz * (z_hub + 0.1)],
                [r_bore - 0.1, sz * (z_hub - ch_bore)]
            ]);

            polygon([
                [r_hub + 0.1, sz * (z_hub + 0.1)],
                [r_hub - ch_hub_od, sz * (z_hub + 0.1)],
                [r_hub + 0.1, sz * (z_hub - ch_hub_od)]
            ]);

            polygon([
                [r_rim_in - 0.1, sz * (z_rim + 0.1)],
                [r_rim_in + ch_hub_od, sz * (z_rim + 0.1)],
                [r_rim_in - 0.1, sz * (z_rim - ch_hub_od)]
            ]);
        }
    }
}

module complete_gear() {
    difference() {
        union() {

            rotate_extrude(angle = 360)
                body_axial_cross_section_2d();

            intersection() {

                linear_extrude(
                    height = b_rim,
                    center = true,
                    twist = twist_angle,
                    slices = extrude_slices,
                    convexity = 10
                )
                difference() {
                    gear_2d_profile();
                    circle(d = d_rim_in + 2);
                }

                rotate_extrude(angle = 360)
                    polygon([
                        [0, -b_rim/2],
                        [d_a/2 - ch_rim, -b_rim/2],
                        [d_a/2, -b_rim/2 + ch_rim],
                        [d_a/2,  b_rim/2 - ch_rim],
                        [d_a/2 - ch_rim,  b_rim/2],
                        [0,  b_rim/2]
                    ]);
            }
        }

        for (i = [0 : n_holes - 1]) {
            rotate([0, 0, i * (360 / n_holes)])
                translate([d_web_hole / 2, 0, 0])
                    cylinder(h = b_hub + 2, d = d_hole, center = true);
        }

        key_top_y = key_total - (d_bore / 2);
        linear_extrude(height = b_hub + 4, center = true)
            offset(r = key_r_max)
            offset(delta = -key_r_max)
            translate([-key_w / 2, 0])
                square([key_w, key_top_y]);

        if (cutaway_section) {
            translate([0, 0, -b_hub])
                cube([d_a, d_a, b_hub * 2]);
        }
    }
}

complete_gear();
