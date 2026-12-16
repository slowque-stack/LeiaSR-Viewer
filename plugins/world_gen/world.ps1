<#
.SYNOPSIS
    Makes a 3D world and writes it as an OBJ file with colours, for LeiaSR Viewer (the 3D World plugin) or any 3D program.

.DESCRIPTION
    Land from noise (or from a picture), water, trees, rocks and clouds, standing on a base like a diorama.
    Y is up and the land is 20 units wide. Runs in Windows PowerShell 5.1 and in PowerShell 7; the number crunching
    is a small C# class that PowerShell compiles on the spot.

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File world.ps1 -Out C:\Worlds\islands.obj -Biome Islands -Seed 7
#>
param(
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$Seed = 1,
    [ValidateSet('Meadow', 'Mountains', 'Islands', 'Desert', 'Snow', 'Alien')][string]$Biome = 'Meadow',
    [ValidateRange(16, 512)][int]$Detail = 160,
    [ValidateRange(0.1, 50)][double]$Height = 3.5,
    [ValidateRange(0, 0.95)][double]$Water = 0.25,
    [ValidateRange(0, 1)][double]$Roughness = 0.5,
    [ValidateRange(0.1, 10)][double]$HillSize = 1.0,
    [ValidateRange(0, 1)][double]$Trees = 0.5,
    [ValidateRange(0, 1)][double]$Rocks = 0.3,
    [ValidateRange(0, 1)][double]$Clouds = 0.3,
    [string]$Picture = ''   # from the plugin: width, height (int32), then r g b height bytes for each point
)

$ErrorActionPreference = 'Stop'

$source = @'
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;

public class LeiaWorld1
{
    public int NX = 160, NZ = 160;           // squares along x and z
    public double EX = 10, EZ = 10;          // half the land's width and depth
    public double Height = 3.5, Water = 0.25, Rough = 0.5, Scale = 1.0, Trees = 0.5, Rocks = 0.3, Clouds = 0.3;
    public string Biome = "Meadow";
    public int Seed;

    byte[] pic;
    double[] H;                              // 0..1, times Height
    readonly List<double> V = new List<double>();   // x y z r g b
    readonly List<int> F = new List<int>();
    readonly Random R;
    double[][] stops; double[] at;
    double[] rock, water, dirt, trunk, leaf;

    public LeiaWorld1(int seed) { Seed = seed; R = new Random(seed); }
    public int Vertices { get { return V.Count / 6; } }
    public int Triangles { get { return F.Count / 3; } }

    public void LoadPicture(string path)
    {
        byte[] b = File.ReadAllBytes(path);
        int w = BitConverter.ToInt32(b, 0), h = BitConverter.ToInt32(b, 4);
        if (w < 9 || h < 9 || b.LongLength < 8L + (long)w * h * 4) throw new Exception("The picture file is damaged.");
        pic = b; NX = w - 1; NZ = h - 1;
        if (NX >= NZ) { EX = 10; EZ = 10.0 * NZ / NX; } else { EZ = 10; EX = 10.0 * NX / NZ; }
    }

    public void Build()
    {
        Palette();
        MakeHeights();
        Land();
        Scatter();
    }

    // ---- noise ----
    static double Grad(int ix, int iy, int s, double dx, double dy)
    {
        uint h;
        unchecked
        {
            h = (uint)ix * 73856093u ^ (uint)iy * 19349663u ^ (uint)s * 83492791u;
            h ^= h >> 13; h *= 1274126177u; h ^= h >> 16;
        }
        double a = (h & 0xFFFF) / 65536.0 * 6.283185307179586;
        return Math.Cos(a) * dx + Math.Sin(a) * dy;
    }
    static double Fade(double t) { return t * t * t * (t * (t * 6 - 15) + 10); }
    static double Noise(double x, double y, int s)
    {
        int ix = (int)Math.Floor(x), iy = (int)Math.Floor(y);
        double fx = x - ix, fy = y - iy, u = Fade(fx), v = Fade(fy);
        double a = Grad(ix, iy, s, fx, fy), b = Grad(ix + 1, iy, s, fx - 1, fy);
        double c = Grad(ix, iy + 1, s, fx, fy - 1), d = Grad(ix + 1, iy + 1, s, fx - 1, fy - 1);
        double top = a + (b - a) * u, bottom = c + (d - c) * u;
        return top + (bottom - top) * v;
    }
    double Fbm(double x, double y, int s)
    {
        double sum = 0, amp = 1, norm = 0, f = 1, gain = 0.35 + 0.3 * Rough;
        for (int o = 0; o < 6; o++) { sum += amp * Noise(x * f, y * f, s + o * 101); norm += amp; amp *= gain; f *= 2.03; }
        return sum / norm;
    }
    double Ridge(double x, double y, int s)
    {
        double sum = 0, amp = 1, norm = 0, f = 1, gain = 0.35 + 0.3 * Rough;
        for (int o = 0; o < 6; o++)
        {
            double n = 1 - Math.Abs(Noise(x * f, y * f, s + o * 131) * 1.4);
            sum += amp * n * n; norm += amp; amp *= gain; f *= 2.03;
        }
        return sum / norm;
    }

    // ---- colours ----
    static double[] C(double r, double g, double b) { return new double[] { r, g, b }; }
    static double[] Mul(double[] c, double f) { return C(c[0] * f, c[1] * f, c[2] * f); }
    static double[] Mix(double[] a, double[] b, double t) { return C(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t); }
    static double Clamp(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }
    double[] Jit(double[] c, double a)
    {
        double f = 1 + a * (R.NextDouble() * 2 - 1);
        return C(c[0] * f * (1 + a * (R.NextDouble() - 0.5)), c[1] * f * (1 + a * (R.NextDouble() - 0.5)), c[2] * f * (1 + a * (R.NextDouble() - 0.5)));
    }

    void Ramp(double[] t, params double[][] c) { at = t; stops = c; }
    double[] RampAt(double u)
    {
        u = Clamp(u, 0, 1);
        for (int k = 1; k < at.Length; k++)
            if (u <= at[k]) return Mix(stops[k - 1], stops[k], (u - at[k - 1]) / Math.Max(1e-9, at[k] - at[k - 1]));
        return stops[stops.Length - 1];
    }

    void Palette()
    {
        trunk = C(0.36, 0.24, 0.14); dirt = C(0.42, 0.3, 0.2); leaf = C(0.2, 0.45, 0.18);
        switch (Biome)
        {
            case "Mountains":
                Ramp(new double[] { 0, 0.3, 0.55, 0.72, 0.8, 1 }, C(0.33, 0.52, 0.25), C(0.22, 0.38, 0.18), C(0.42, 0.4, 0.37), C(0.5, 0.48, 0.46), C(0.95, 0.96, 0.98), C(1, 1, 1));
                rock = C(0.42, 0.4, 0.38); water = C(0.18, 0.38, 0.55); leaf = C(0.14, 0.32, 0.16); break;
            case "Islands":
                Ramp(new double[] { 0, 0.1, 0.2, 0.7, 1 }, C(0.95, 0.88, 0.64), C(0.92, 0.84, 0.6), C(0.32, 0.66, 0.26), C(0.14, 0.45, 0.15), C(0.45, 0.4, 0.35));
                rock = C(0.45, 0.4, 0.35); water = C(0.08, 0.62, 0.74); leaf = C(0.2, 0.55, 0.2); break;
            case "Desert":
                Ramp(new double[] { 0, 0.5, 1 }, C(0.94, 0.79, 0.52), C(0.88, 0.67, 0.41), C(0.74, 0.48, 0.3));
                rock = C(0.68, 0.43, 0.28); water = C(0.14, 0.55, 0.6); dirt = C(0.6, 0.4, 0.25); leaf = C(0.3, 0.55, 0.28); break;
            case "Snow":
                Ramp(new double[] { 0, 0.6, 1 }, C(0.86, 0.9, 0.96), C(0.95, 0.97, 1), C(1, 1, 1));
                rock = C(0.4, 0.42, 0.48); water = C(0.6, 0.8, 0.9); dirt = C(0.35, 0.33, 0.35); leaf = C(0.12, 0.28, 0.2); break;
            case "Alien":
                Ramp(new double[] { 0, 0.4, 0.7, 1 }, C(0.36, 0.14, 0.46), C(0.56, 0.2, 0.6), C(0.2, 0.6, 0.56), C(0.9, 0.85, 0.4));
                rock = C(0.25, 0.1, 0.3); water = C(0.2, 0.92, 0.7); dirt = C(0.22, 0.1, 0.25); trunk = C(0.9, 0.86, 0.8); break;
            default:
                Ramp(new double[] { 0, 0.04, 0.45, 0.78, 0.9, 1 }, C(0.86, 0.8, 0.56), C(0.36, 0.62, 0.26), C(0.25, 0.46, 0.2), C(0.47, 0.44, 0.4), C(0.94, 0.95, 0.97), C(1, 1, 1));
                rock = C(0.46, 0.43, 0.39); water = C(0.2, 0.45, 0.7); break;
        }
    }

    // ---- the land ----
    double X(int i) { return -EX + 2 * EX * i / NX; }
    double Z(int j) { return -EZ + 2 * EZ * j / NZ; }
    int Id(int i, int j) { return j * (NX + 1) + i; }

    void MakeHeights()
    {
        H = new double[(NX + 1) * (NZ + 1)];
        double k = 0.18 / Scale, lo = double.MaxValue, hi = double.MinValue;
        for (int j = 0; j <= NZ; j++)
            for (int i = 0; i <= NX; i++)
            {
                double x = X(i), z = Z(j), px = x * k, pz = z * k, h;
                if (pic != null) h = pic[8 + Id(i, j) * 4 + 3] / 255.0 + 0.1 * Rough * Fbm(px * 3, pz * 3, Seed);
                else switch (Biome)
                    {
                        case "Mountains": h = 0.3 * Fbm(px, pz, Seed) + Ridge(px * 0.8, pz * 0.8, Seed + 3); break;
                        case "Islands":
                            double r = Math.Sqrt(x * x + z * z) / Math.Max(EX, EZ);
                            h = 0.25 + 1.4 * Fbm(px * 1.6, pz * 1.6, Seed) - 1.3 * r * r;
                            h = Math.Max(h, -0.35 + 0.1 * Fbm(px * 3, pz * 3, Seed + 11)); break;  // sea floor, so the islands stay islands
                        case "Desert":
                            h = 0.5 * Fbm(px * 0.6, pz * 0.6, Seed) + 0.1 * Fbm(px * 2, pz * 2, Seed + 9)
                              + 0.12 * Math.Sin(px * 10 + pz * 3 + 4 * Fbm(px * 0.8, pz * 0.8, Seed + 5)); break;
                        case "Snow": h = 0.6 * Fbm(px, pz, Seed) + 0.5 * Ridge(px * 0.6, pz * 0.6, Seed + 3); break;
                        case "Alien": h = Fbm(px, pz, Seed) + 0.3 * Ridge(px * 1.5, pz * 1.5, Seed + 3); break;
                        default: h = Fbm(px, pz, Seed) + 0.4 * Fbm(px * 0.35, pz * 0.35, Seed + 7); break;
                    }
                H[Id(i, j)] = h; lo = Math.Min(lo, h); hi = Math.Max(hi, h);
            }
        double span = Math.Max(1e-9, hi - lo);
        for (int n = 0; n < H.Length; n++)
        {
            double h = (H[n] - lo) / span;
            if (pic == null)
                switch (Biome)
                {
                    case "Meadow": h = Math.Pow(h, 1.5); break;
                    case "Mountains": h = Math.Pow(h, 1.2); break;
                    case "Snow": h = Math.Pow(h, 1.3); break;
                    case "Alien": double t = h * 6, fl = Math.Floor(t); h = Math.Min(1, (fl + Math.Pow(t - fl, 4)) / 6); break;
                }
            H[n] = h;
        }
    }

    double SlopeAt(int i, int j)
    {
        int a = Math.Max(0, i - 1), b = Math.Min(NX, i + 1), c = Math.Max(0, j - 1), d = Math.Min(NZ, j + 1);
        double dx = (H[Id(b, j)] - H[Id(a, j)]) * Height / (X(b) - X(a));
        double dz = (H[Id(i, d)] - H[Id(i, c)]) * Height / (Z(d) - Z(c));
        return Math.Sqrt(dx * dx + dz * dz);
    }

    double HeightAt(double x, double z)    // world units
    {
        double fi = Clamp((x + EX) / (2 * EX) * NX, 0, NX - 1e-6), fj = Clamp((z + EZ) / (2 * EZ) * NZ, 0, NZ - 1e-6);
        int i = (int)fi, j = (int)fj; double u = fi - i, v = fj - j;
        double a = H[Id(i, j)] + (H[Id(i + 1, j)] - H[Id(i, j)]) * u;
        double b = H[Id(i, j + 1)] + (H[Id(i + 1, j + 1)] - H[Id(i, j + 1)]) * u;
        return (a + (b - a) * v) * Height;
    }

    void Land()
    {
        double wl = Water, wy = Water * Height, bottom = -0.6;
        int first = Vertices;
        for (int j = 0; j <= NZ; j++)
            for (int i = 0; i <= NX; i++)
            {
                double h = H[Id(i, j)], x = X(i), z = Z(j);
                double[] c;
                if (pic != null)
                {
                    int p = 8 + Id(i, j) * 4;
                    c = C(pic[p] / 255.0, pic[p + 1] / 255.0, pic[p + 2] / 255.0);
                }
                else
                {
                    c = RampAt(h >= wl ? (h - wl) / Math.Max(1e-6, 1 - wl) : 0);
                    if (h >= wl) c = Mix(c, rock, Clamp((SlopeAt(i, j) - 0.7) / 0.6, 0, Biome == "Desert" ? 0.5 : 0.85));
                    c = Mul(c, 1 + 0.12 * Noise(x * 2.3, z * 2.3, Seed + 50));
                }
                if (h < wl && wl > 0) c = Mix(c, Mul(c, 0.45), Clamp((wl - h) / wl * 1.5, 0, 1));
                Vt(x, h * Height, z, c);
            }
        for (int j = 0; j < NZ; j++)
            for (int i = 0; i < NX; i++)
            {
                int a = first + Id(i, j), b = first + Id(i, j + 1), c = first + Id(i + 1, j), d = first + Id(i + 1, j + 1);
                F.Add(a); F.Add(b); F.Add(c);      // facing up: x to the right, z towards you
                F.Add(c); F.Add(b); F.Add(d);
            }

        // the sides of the base, and of the water at the edges
        for (int k = 0; k < NX; k++) { Side(k, 0, k + 1, 0, 0, -1, bottom, wy); Side(k, NZ, k + 1, NZ, 0, 1, bottom, wy); }
        for (int k = 0; k < NZ; k++) { Side(0, k, 0, k + 1, -1, 0, bottom, wy); Side(NX, k, NX, k + 1, 1, 0, bottom, wy); }
        int[] q = { Vt(-EX, bottom, -EZ, Mul(dirt, 0.5)), Vt(EX, bottom, -EZ, Mul(dirt, 0.5)), Vt(EX, bottom, EZ, Mul(dirt, 0.5)), Vt(-EX, bottom, EZ, Mul(dirt, 0.5)) };
        TriDir(q[0], q[1], q[2], 0, -1, 0); TriDir(q[0], q[2], q[3], 0, -1, 0);

        if (Water <= 0.005) return;
        int wn = 48, w0 = Vertices;
        for (int j = 0; j <= wn; j++)
            for (int i = 0; i <= wn; i++)
            {
                double x = -EX + 2 * EX * i / wn, z = -EZ + 2 * EZ * j / wn;
                Vt(x, wy, z, Mul(water, 1 + 0.06 * Noise(x * 0.9, z * 0.9, Seed + 60)));
            }
        for (int j = 0; j < wn; j++)
            for (int i = 0; i < wn; i++)
            {
                int a = w0 + j * (wn + 1) + i, b = a + wn + 1;
                F.Add(a); F.Add(b); F.Add(a + 1); F.Add(a + 1); F.Add(b); F.Add(b + 1);
            }
    }

    void Side(int i0, int j0, int i1, int j1, double ox, double oz, double bottom, double wy)
    {
        double x0 = X(i0), z0 = Z(j0), x1 = X(i1), z1 = Z(j1), t0 = H[Id(i0, j0)] * Height, t1 = H[Id(i1, j1)] * Height;
        Quad(x0, z0, x1, z1, bottom, bottom, t0, t1, Mul(dirt, 0.55), dirt, ox, oz);
        if (Water > 0.005 && (t0 < wy || t1 < wy))
            Quad(x0, z0, x1, z1, t0, t1, Math.Max(t0, wy), Math.Max(t1, wy), Mul(water, 0.7), Mul(water, 0.9), ox, oz);
    }

    void Quad(double x0, double z0, double x1, double z1, double b0, double b1, double u0, double u1, double[] cb, double[] cu, double ox, double oz)
    {
        int a = Vt(x0, b0, z0, cb), b = Vt(x1, b1, z1, cb), c = Vt(x1, u1, z1, cu), d = Vt(x0, u0, z0, cu);
        TriDir(a, b, c, ox, 0, oz); TriDir(a, c, d, ox, 0, oz);
    }

    // ---- things on the land ----
    void Scatter()
    {
        double area = EX * EZ / 100.0, wy = Water * Height;
        double treeline = Biome == "Mountains" ? 0.55 : Biome == "Snow" ? 0.7 : Biome == "Desert" ? 1.01 : 0.8;
        int want = (int)(Trees * (Biome == "Desert" ? 250 : 1400) * area), placed = 0;
        for (int tries = 0; tries < want * 10 && placed < want; tries++)
        {
            double x = (R.NextDouble() * 2 - 1) * EX * 0.97, z = (R.NextDouble() * 2 - 1) * EZ * 0.97, y = HeightAt(x, z);
            double u = (y / Height - Water) / Math.Max(1e-6, 1 - Water);
            if (y < wy + 0.05 || u > treeline || Steep(x, z) > 0.9) continue;
            if (R.NextDouble() > Clamp(0.45 + 1.6 * Noise(x * 0.22, z * 0.22, Seed + 77), 0.03, 1)) continue;  // woods and clearings
            double s = 0.45 + 0.45 * R.NextDouble();
            switch (Biome)
            {
                case "Mountains": Pine(x, y - 0.02, z, s, false); break;
                case "Snow": Pine(x, y - 0.02, z, s, true); break;
                case "Islands": if (u < 0.4) Palm(x, y - 0.02, z, s); else Broadleaf(x, y - 0.02, z, s); break;
                case "Desert": Cactus(x, y - 0.02, z, s); break;
                case "Alien": Mushroom(x, y - 0.02, z, s); break;
                default: if (R.NextDouble() < 0.6) Broadleaf(x, y - 0.02, z, s); else Pine(x, y - 0.02, z, s, false); break;
            }
            placed++;
        }
        int stones = (int)(Rocks * 260 * area);
        for (int n = 0; n < stones; n++)
        {
            double x = (R.NextDouble() * 2 - 1) * EX * 0.96, z = (R.NextDouble() * 2 - 1) * EZ * 0.96, y = HeightAt(x, z);
            if (y < wy - 0.3 && R.NextDouble() < 0.7) { n--; stones--; continue; }
            double r = 0.05 + 0.2 * Math.Pow(R.NextDouble(), 2.5);
            double[] c = Jit(rock, 0.15);
            Sphere(x, y - 0.3 * r, z, r * (0.8 + 0.5 * R.NextDouble()), r * 0.7, r * (0.8 + 0.5 * R.NextDouble()), 6, 4, Mul(c, 1.1), Mul(c, 0.6), 0.3);
        }
        int puffs = (int)(Clouds * 14 * area);
        for (int n = 0; n < puffs; n++)
        {
            double cx = (R.NextDouble() * 2 - 1) * EX * 0.85, cz = (R.NextDouble() * 2 - 1) * EZ * 0.85, cy = Height * 1.2 + 0.6 + R.NextDouble() * 0.8;
            int blobs = 3 + R.Next(4);
            for (int b = 0; b < blobs; b++)
            {
                double r = 0.35 + 0.5 * R.NextDouble();
                Sphere(cx + (R.NextDouble() - 0.5) * 1.6, cy + (R.NextDouble() - 0.5) * 0.25, cz + (R.NextDouble() - 0.5) * 0.9, r, r * 0.55, r, 8, 5,
                    Biome == "Alien" ? C(0.95, 0.85, 1) : C(1, 1, 1), C(0.78, 0.8, 0.86), 0.1);
            }
        }
    }

    double Steep(double x, double z)
    {
        double d = 2 * EX / NX;
        double dx = (HeightAt(x + d, z) - HeightAt(x - d, z)) / (2 * d), dz = (HeightAt(x, z + d) - HeightAt(x, z - d)) / (2 * d);
        return Math.Sqrt(dx * dx + dz * dz);
    }

    void Pine(double x, double y, double z, double s, bool snowy)
    {
        Prism(x, y, z, 0.035 * s, 0.2 * s, 5, trunk, Mul(trunk, 0.7));
        double[] c = Jit(leaf, 0.15);
        for (int k = 0; k < 3; k++)
        {
            double[] top = snowy && k == 2 ? C(0.95, 0.97, 1) : Mul(c, 1.15);
            Cone(x, y + (0.12 + 0.17 * k) * s, z, (0.24 - 0.06 * k) * s, (0.38 - 0.06 * k) * s, 7, top, Mul(c, 0.65));
        }
    }

    void Broadleaf(double x, double y, double z, double s)
    {
        Prism(x, y, z, 0.04 * s, 0.32 * s, 5, trunk, Mul(trunk, 0.7));
        double[] c = Jit(Biome == "Islands" ? C(0.22, 0.52, 0.2) : C(0.28, 0.52, 0.2), 0.18);
        Sphere(x, y + 0.45 * s, z, 0.25 * s, 0.21 * s, 0.25 * s, 7, 5, Mul(c, 1.2), Mul(c, 0.6), 0.15);
        double a = R.NextDouble() * 6.283;
        Sphere(x + Math.Cos(a) * 0.12 * s, y + 0.38 * s, z + Math.Sin(a) * 0.12 * s, 0.16 * s, 0.14 * s, 0.16 * s, 6, 4, Mul(c, 1.1), Mul(c, 0.6), 0.15);
    }

    void Palm(double x, double y, double z, double s)
    {
        double lean = R.NextDouble() * 6.283, tx = x + Math.Cos(lean) * 0.08 * s, tz = z + Math.Sin(lean) * 0.08 * s, ty = y + 0.6 * s;
        int[] b = Ring(x, y, z, 0.03 * s, 0.03 * s, 5, 0, Mul(trunk, 0.8), 0), t = Ring(tx, ty, tz, 0.022 * s, 0.022 * s, 5, 0, C(0.55, 0.42, 0.28), 0);
        for (int k = 0; k < 5; k++) { int k1 = (k + 1) % 5; TriAway(b[k], b[k1], t[k1], x, y + 0.3 * s, z); TriAway(b[k], t[k1], t[k], x, y + 0.3 * s, z); }
        double[] c = Jit(leaf, 0.15);
        int blades = 6, top = Vt(tx, ty + 0.03 * s, tz, Mul(c, 0.8));
        for (int k = 0; k < blades; k++)
        {
            double a = 6.283 * k / blades + R.NextDouble() * 0.4, ca = Math.Cos(a), sa = Math.Sin(a);
            int tip = Vt(tx + ca * 0.4 * s, ty - 0.12 * s, tz + sa * 0.4 * s, Mul(c, 1.1));
            int l = Vt(tx + ca * 0.2 * s - sa * 0.07 * s, ty + 0.05 * s, tz + sa * 0.2 * s + ca * 0.07 * s, c);
            int r = Vt(tx + ca * 0.2 * s + sa * 0.07 * s, ty + 0.05 * s, tz + sa * 0.2 * s - ca * 0.07 * s, c);
            TriDir(top, l, tip, 0, 1, 0); TriDir(top, tip, r, 0, 1, 0);       // leaves are seen from both sides
            TriDir(top, l, tip, 0, -1, 0); TriDir(top, tip, r, 0, -1, 0);
        }
        Sphere(tx, ty - 0.02 * s, tz, 0.04 * s, 0.04 * s, 0.04 * s, 5, 3, C(0.45, 0.32, 0.15), C(0.3, 0.2, 0.1), 0);
    }

    void Cactus(double x, double y, double z, double s)
    {
        double[] c = Jit(leaf, 0.12);
        Prism(x, y, z, 0.05 * s, 0.5 * s, 6, Mul(c, 1.1), Mul(c, 0.7));
        double a = R.NextDouble() * 6.283;
        for (int side = -1; side <= 1; side += 2)
        {
            if (R.NextDouble() < 0.3) continue;
            double ax = x + side * Math.Cos(a) * 0.1 * s, az = z + side * Math.Sin(a) * 0.1 * s, ay = y + (0.18 + 0.08 * R.NextDouble()) * s;
            Sphere((x + ax) / 2, ay, (z + az) / 2, 0.055 * s, 0.04 * s, 0.055 * s, 6, 3, c, Mul(c, 0.7), 0);
            Prism(ax, ay, az, 0.035 * s, 0.17 * s, 6, Mul(c, 1.1), Mul(c, 0.75));
        }
    }

    void Mushroom(double x, double y, double z, double s)
    {
        Prism(x, y, z, 0.045 * s, 0.3 * s, 6, trunk, Mul(trunk, 0.75));
        double[][] caps = { C(0.95, 0.2, 0.7), C(0.2, 0.9, 0.95), C(1, 0.55, 0.15), C(0.6, 1, 0.3) };
        double[] c = Jit(caps[R.Next(caps.Length)], 0.1);
        Cone(x, y + 0.26 * s, z, 0.22 * s, 0.14 * s, 9, Mul(c, 1.15), Mul(c, 0.45));
    }

    // ---- shapes ----
    int Vt(double x, double y, double z, double[] c)
    {
        V.Add(x); V.Add(y); V.Add(z);
        V.Add(Clamp(c[0], 0, 1)); V.Add(Clamp(c[1], 0, 1)); V.Add(Clamp(c[2], 0, 1));
        return V.Count / 6 - 1;
    }

    void TriDir(int a, int b, int c, double dx, double dy, double dz)    // its front towards (dx, dy, dz)
    {
        double ax = V[a * 6], ay = V[a * 6 + 1], az = V[a * 6 + 2];
        double ux = V[b * 6] - ax, uy = V[b * 6 + 1] - ay, uz = V[b * 6 + 2] - az;
        double vx = V[c * 6] - ax, vy = V[c * 6 + 1] - ay, vz = V[c * 6 + 2] - az;
        double nx = uy * vz - uz * vy, ny = uz * vx - ux * vz, nz = ux * vy - uy * vx;
        if (nx * nx + ny * ny + nz * nz < 1e-16) return;    // no area
        F.Add(a);
        if (nx * dx + ny * dy + nz * dz >= 0) { F.Add(b); F.Add(c); } else { F.Add(c); F.Add(b); }
    }

    void TriAway(int a, int b, int c, double cx, double cy, double cz)    // its front away from a point inside
    {
        TriDir(a, b, c, (V[a * 6] + V[b * 6] + V[c * 6]) / 3 - cx, (V[a * 6 + 1] + V[b * 6 + 1] + V[c * 6 + 1]) / 3 - cy,
            (V[a * 6 + 2] + V[b * 6 + 2] + V[c * 6 + 2]) / 3 - cz);
    }

    int[] Ring(double x, double y, double z, double rx, double rz, int n, double turn, double[] c, double jit)
    {
        int[] r = new int[n];
        for (int k = 0; k < n; k++)
        {
            double a = turn + 6.283185307179586 * k / n, f = 1 + jit * (R.NextDouble() * 2 - 1);
            r[k] = Vt(x + Math.Cos(a) * rx * f, y, z + Math.Sin(a) * rz * f, c);
        }
        return r;
    }

    void Cone(double x, double y, double z, double r, double h, int n, double[] top, double[] bottom)
    {
        int[] ring = Ring(x, y, z, r, r, n, R.NextDouble() * 6.283, bottom, 0.12);
        int apex = Vt(x + (R.NextDouble() - 0.5) * 0.1 * r, y + h, z + (R.NextDouble() - 0.5) * 0.1 * r, top), mid = Vt(x, y, z, Mul(bottom, 0.7));
        for (int k = 0; k < n; k++)
        {
            int k1 = (k + 1) % n;
            TriAway(ring[k], ring[k1], apex, x, y + h * 0.3, z);
            TriDir(mid, ring[k], ring[k1], 0, -1, 0);
        }
    }

    void Prism(double x, double y, double z, double r, double h, int n, double[] top, double[] bottom)
    {
        double turn = R.NextDouble() * 6.283;
        int[] b = Ring(x, y, z, r, r, n, turn, bottom, 0), t = Ring(x, y + h, z, r, r, n, turn, top, 0);
        int cap = Vt(x, y + h, z, top);
        for (int k = 0; k < n; k++)
        {
            int k1 = (k + 1) % n;
            TriAway(b[k], b[k1], t[k1], x, y + h / 2, z); TriAway(b[k], t[k1], t[k], x, y + h / 2, z);
            TriDir(cap, t[k], t[k1], 0, 1, 0);
        }
    }

    void Sphere(double x, double y, double z, double rx, double ry, double rz, int slices, int stacks, double[] top, double[] bottom, double jit)
    {
        int up = Vt(x, y + ry, z, top), down = Vt(x, y - ry, z, bottom);
        int[][] rings = new int[stacks - 1][];
        double turn = R.NextDouble() * 6.283;
        for (int k = 1; k < stacks; k++)
        {
            double phi = Math.PI * k / stacks, sy = Math.Cos(phi), sr = Math.Sin(phi);
            rings[k - 1] = Ring(x, y + sy * ry, z, rx * sr, rz * sr, slices, turn + k * 0.3, Mix(bottom, top, (sy + 1) / 2), jit);
        }
        for (int s = 0; s < slices; s++)
        {
            int s1 = (s + 1) % slices;
            TriAway(up, rings[0][s], rings[0][s1], x, y, z);
            TriAway(down, rings[stacks - 2][s], rings[stacks - 2][s1], x, y, z);
            for (int k = 0; k < stacks - 2; k++)
            {
                TriAway(rings[k][s], rings[k + 1][s], rings[k + 1][s1], x, y, z);
                TriAway(rings[k][s], rings[k + 1][s1], rings[k][s1], x, y, z);
            }
        }
    }

    // ---- the file ----
    public void Save(string path)
    {
        CultureInfo ci = CultureInfo.InvariantCulture;
        StringBuilder sb = new StringBuilder(V.Count * 9 + F.Count * 8);
        sb.Append("# A 3D world made by world.ps1 (the 3D World plugin of LeiaSR Viewer)\n");
        sb.Append("# biome ").Append(pic != null ? "picture" : Biome).Append(", seed ").Append(Seed.ToString(ci)).Append("; x y z r g b, y up\n");
        for (int i = 0; i < V.Count; i += 6)
        {
            sb.Append("v ").Append(V[i].ToString("0.####", ci)).Append(' ').Append(V[i + 1].ToString("0.####", ci)).Append(' ').Append(V[i + 2].ToString("0.####", ci));
            sb.Append(' ').Append(V[i + 3].ToString("0.###", ci)).Append(' ').Append(V[i + 4].ToString("0.###", ci)).Append(' ').Append(V[i + 5].ToString("0.###", ci)).Append('\n');
        }
        for (int i = 0; i < F.Count; i += 3)
            sb.Append("f ").Append(F[i] + 1).Append(' ').Append(F[i + 1] + 1).Append(' ').Append(F[i + 2] + 1).Append('\n');
        string part = path + ".part";
        File.WriteAllText(part, sb.ToString(), new UTF8Encoding(false));
        if (File.Exists(path)) File.Delete(path);
        File.Move(part, path);
    }
}
'@

try {
    if (-not ('LeiaWorld1' -as [type])) { Add-Type -TypeDefinition $source -Language CSharp }
    $Out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Out)
    $dir = Split-Path -Parent $Out
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }

    $w = [LeiaWorld1]::new($Seed)
    $w.Biome = $Biome; $w.Height = $Height; $w.Water = $Water; $w.Rough = $Roughness; $w.Scale = $HillSize
    $w.Trees = $Trees; $w.Rocks = $Rocks; $w.Clouds = $Clouds
    if ($Picture) {
        $w.LoadPicture($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Picture))
        Write-Output ("Making a world from a picture, {0} x {1} squares, seed {2}" -f $w.NX, $w.NZ, $Seed)
    } else {
        $w.NX = $Detail; $w.NZ = $Detail
        Write-Output ("Making a world: {0}, {1} x {1} squares, seed {2}" -f $Biome, $Detail, $Seed)
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $w.Build()
    $w.Save($Out)
    Write-Output ("Wrote {0}: {1} points, {2} triangles, in {3:0.0} s" -f $Out, $w.Vertices, $w.Triangles, $clock.Elapsed.TotalSeconds)
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
