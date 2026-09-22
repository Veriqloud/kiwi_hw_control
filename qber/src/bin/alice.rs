use comm::gc_comms::*;
use comm::qber_comms::*;

//use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
//use std::sync::Arc;

use clap::Parser;
use comm::read_message;
use comm::write_message;
use std::fmt;
use std::fs::{File, OpenOptions};
use std::io::Read;
use std::net::TcpStream;
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::io::{Write, Seek, SeekFrom};
use std::time::Instant;

use qber::config::AliceConfig;
use qber::BATCHSIZE;
    
// catch ctl-c and store it here; then propagate the stop and exit all threads
static STOP: Mutex<bool> = Mutex::new(false);


#[derive(Parser, Debug)]
struct Cli {
    /// number of clicks to average over
    num: u32,
    /// Provide a config file for the fifos.
    #[arg(short, default_value_os_t = PathBuf::from("/home/vq-user/config/qber.json"))]
    pub config_path: PathBuf,
    /// Provide a config file for the network.
    #[arg(short, default_value = "/home/vq-user/config/network.json")]
    pub network_path: String,
    /// Where to write the qber matrix output.
    #[arg(short = 'o', long, default_value_os_t = PathBuf::from("/tmp/qber.txt"))]
    pub out_path: PathBuf,
}

// for printing the matrix nicely
struct QberMatrix([[f64; 4]; 4]);

impl fmt::Display for QberMatrix {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        let m = self.0;
        write!(
            f,
            "{:>6.2}  {:>6.2}  {:>6.2}  {:>6.2}
{:>6.2}  {:>6.2}  {:>6.2}  {:>6.2}
{:>6.2}  {:>6.2}  {:>6.2}  {:>6.2}
{:>6.2}  {:>6.2}  {:>6.2}  {:>6.2}",
            m[0][0],
            m[0][1],
            m[0][2],
            m[0][3],
            m[1][0],
            m[1][1],
            m[1][2],
            m[1][3],
            m[2][0],
            m[2][1],
            m[2][2],
            m[2][3],
            m[3][0],
            m[3][1],
            m[3][2],
            m[3][3]
        )
    }
}



// receive angles from Bob in a loop
fn recv_angles(
    bob: &mut TcpStream,
    config: &AliceConfig,
    num: u32,
    out_path: &PathBuf,
) -> std::io::Result<()> {

    let mut file_angles = OpenOptions::new()
        .read(true)
        .open(&config.angle_file_path)
        .expect("opening angle file");

    let mut file_qber_out = OpenOptions::new()
        .write(true)
        .create(true)
        .open(out_path)
        .expect("opening qber_out file");


    // angles stream is 128bit = 32 angles;
    let mut aa: [u8; BATCHSIZE/2] = [0; BATCHSIZE/2];
    let mut ab: [u8; BATCHSIZE/2] = [0; BATCHSIZE/2];

    // result stream is 1byte = 1result;
    let mut r: [u8; BATCHSIZE] = [0; BATCHSIZE];


    loop {
        // 4x4 matrix for statistics
        let mut m0: [[u32; 4]; 4] = [[0; 4]; 4];
        let mut m1: [[u32; 4]; 4] = [[0; 4]; 4];
        // decoy statistics
        let mut d: [u32; 4] = [0; 4];
        // per-intensity-value key-basis totals and errors (same angle pairs as the qber below)
        let mut t_d: [u32; 4] = [0; 4];
        let mut e_d: [u32; 4] = [0; 4];
        // alice/bob angle histograms, for checking the basis-choice probabilities
        let mut a: [u32; 4] = [0; 4];
        let mut b: [u32; 4] = [0; 4];

        let now = Instant::now();
        for _ in 0..num / BATCHSIZE as u32 {
            if *STOP.lock().unwrap() {
                return Ok(())
            }

            file_angles.read_exact(&mut aa)?;
            bob.read_exact(&mut ab)?;

            bob.read_exact(&mut r)?;

            // expand angles to array
            let mut aa_expanded: [u8; BATCHSIZE] = [0; BATCHSIZE];
            let mut ab_expanded: [u8; BATCHSIZE] = [0; BATCHSIZE];
            // decoy
            let mut da_expanded: [u8; BATCHSIZE] = [0; BATCHSIZE];
            for i in 0..BATCHSIZE/2 {
                for j in 0..2 {
                    aa_expanded[2 * i + j] = (aa[i] & (0b11 << j * 4)) >> j * 4;
                    ab_expanded[2 * i + j] = (ab[i] & (0b11 << j * 4)) >> j * 4;
                    da_expanded[2 * i + j] = (aa[i] & (0b1100 << j * 4)) >> (j * 4 + 2)
                }
            }
            for i in 0..BATCHSIZE {
                let x = aa_expanded[i] as usize;
                let y = ab_expanded[i] as usize;
                a[x] += 1;
                b[y] += 1;
                if r[i] == 0 {
                    m0[x][y] += 1;
                } else {
                    m1[x][y] += 1;
                }
                // decoy
                let dv = da_expanded[i] as usize;
                d[dv] += 1;
                let key_pair = (x == 1 && y == 0) || (x == 2 && y == 0) || (x == 0 && y == 1) || (x == 0 && y == 2);
                if key_pair {
                    t_d[dv] += 1;
                    let err = if r[i] == 0 { (x == 1 && y == 0) || (x == 0 && y == 1) } else { (x == 2 && y == 0) || (x == 0 && y == 2) };
                    if err {
                        e_d[dv] += 1;
                    }
                }
            }
        }
        // raw per-angle-pair bit counts, one line per batch, for offline fringe fits
        println!("raw m0 {:?} m1 {:?} decoy_t {:?} decoy_e {:?}", m0, m1, t_d, e_d);
        let q_d: Vec<String> = (0..4).map(|j| if t_d[j] == 0 { "-".to_string() } else { format!("{:.2}%", 100. * e_d[j] as f64 / t_d[j] as f64) }).collect();
        println!("decoy {:?}  frac1: {:.4}  qber per value: {:?}", d, d[1] as f64 / (d[0] + d[1]).max(1) as f64, q_d);
        let a_total: u32 = a.iter().sum();
        println!(
            "angles alice {:?}  p(bit0=0): {:.4}  p(bit1=0): {:.4}",
            a,
            (a[0] + a[2]) as f64 / a_total as f64,
            (a[0] + a[1]) as f64 / a_total as f64
        );
        let b_total: u32 = b.iter().sum();
        println!(
            "angles bob   {:?}  p(bit0=0): {:.4}  p(bit1=0): {:.4}",
            b,
            (b[0] + b[2]) as f64 / b_total as f64,
            (b[0] + b[1]) as f64 / b_total as f64
        );

        let mut mdiv: [[f64; 4]; 4] = [[0.; 4]; 4];
        for i in 0..4 {
            for j in 0..4 {
                if m1[i][j] == 0 {
                    mdiv[i][j] = -1.;
                } else {
                    mdiv[i][j] = m0[i][j] as f64 / m1[i][j] as f64;
                }
            }
        }

        let qber_alice =
            (m0[1][0] + m1[2][0]) as f64 / (m0[1][0] + m1[1][0] + m0[2][0] + m1[2][0]) as f64;
        let qber_bob =
            (m0[0][1] + m1[0][2]) as f64 / (m0[0][1] + m1[0][1] + m0[0][2] + m1[0][2]) as f64;
        let qber = (m0[1][0] + m1[2][0] + m0[0][1] + m1[0][2]) as f64
            / (m0[1][0] + m1[1][0] + m0[2][0] + m1[2][0] + m0[0][1] + m1[0][1] + m0[0][2] + m1[0][2])
                as f64;

        let elapsed_time = now.elapsed();
        let counts  = (num / BATCHSIZE as u32) * BATCHSIZE as u32;

        let line = mdiv.iter().map(|row| {
            row.iter()
                .map(|v| format!("{:.4}", v)) // rounding
                .collect::<Vec<_>>()
                .join(", ")
        })
        .collect::<Vec<_>>()
        .join("\n") + "\n" + &format!("{:.6}", qber)[..] + "\n";

        // Move cursor to start and overwrite
        file_qber_out.seek(SeekFrom::Start(0)).expect("seek to 0 on qber_out.txt");
        file_qber_out.write_all(line.as_bytes()).expect("write to qber_out.txt");
        file_qber_out.set_len(line.len() as u64).expect("truncate qber_out.txt"); // truncate if new line is shorter
        file_qber_out.flush()?; // ensure it's written to disk


        println!(
            "counts: {:} ({:6.0} counts/s ) \n{:}",
            counts, counts as f64 /elapsed_time.as_secs_f64(),
            QberMatrix(mdiv)
        );
        println!(
            "qber (alice, bob, total): {:>6.2}  {:>6.2}  {:>6.2}
    ",
            qber_alice * 100.,
            qber_bob * 100.,
            qber * 100.
        );
    }
}


fn main() -> std::io::Result<()> {
    let cli = Cli::parse();
    let config = AliceConfig::from_pathbuf(&cli.config_path);
    let mut bob =
        TcpStream::connect(&config.ip_bob).expect("connecting to Bob_qber via TcpStream\n");

    let mut gc_socket = UnixStream::connect(&config.command_socket_path).expect(&format!(
        "could not connect to UnixStream {:?}",
        &config.command_socket_path
    ));

    ctrlc::set_handler(move || {
        let mut stop = STOP.lock().unwrap();
        if *stop {
            // second ctrl-c while shutdown is pending: force exit; gc notices the
            // closed control socket and tears the session down on its own
            std::process::exit(130);
        }
        *stop = true;
    }).expect("Error setting Ctrl-C handler");


    println!("Sending Start to gc");
    write_message(&mut gc_socket, Request::Start)?;
    let m: Response = read_message(&mut gc_socket)?;
    println!("Got message from gc: {:?}", m);

    write_message(&mut bob, &Qber::SendAngles)?;
    // send Stop to gc even when the receive loop fails, so the session is
    // always shut down and the stack is ready for the next run
    let result = recv_angles(&mut bob, &config, cli.num, &cli.out_path);
    println!("Sending Stop to gc");
    write_message(&mut gc_socket, Request::Stop)?;

    let m: Response = read_message(&mut gc_socket)?;
    println!("Got message from gc: {:?}", m);


    result
}








