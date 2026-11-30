import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.zip.*;

// Usage: java RepackApk.java <in.apk> <out.apk> [entryName=localFile:STORED|DEFLATED ...]
// Strips META-INF signature files (MANIFEST.MF, *.SF, *.RSA, *.DSA, *.EC),
// replaces specified entries with exact ZIP method STORED (0) or DEFLATED (8),
// and copies all other entries preserving their original compression method and bytes.
public class RepackApk {
    static class Replacement {
        final Path file;
        final int method;
        Replacement(Path file, int method) {
            this.file = file;
            this.method = method;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("Usage: java RepackApk.java <in.apk> <out.apk> [entry=file:STORED|DEFLATED ...]");
            System.exit(1);
        }
        Path inPath = Paths.get(args[0]);
        Path outPath = Paths.get(args[1]);
        Map<String, Replacement> replacements = new LinkedHashMap<>();
        for (int i = 2; i < args.length; i++) {
            String spec = args[i];
            int eq = spec.indexOf('=');
            int lastColon = spec.lastIndexOf(':');
            if (eq <= 0 || lastColon <= eq) {
                throw new IllegalArgumentException("Bad spec: " + spec);
            }
            String entryName = spec.substring(0, eq);
            Path localFile = Paths.get(spec.substring(eq + 1, lastColon));
            String mode = spec.substring(lastColon + 1).toUpperCase(Locale.ROOT);
            int method = mode.equals("STORED") ? ZipEntry.STORED : ZipEntry.DEFLATED;
            replacements.put(entryName, new Replacement(localFile, method));
        }

        Set<String> written = new HashSet<>();
        try (ZipFile zf = new ZipFile(inPath.toFile());
             ZipOutputStream zos = new ZipOutputStream(new BufferedOutputStream(Files.newOutputStream(outPath)))) {
            Enumeration<? extends ZipEntry> en = zf.entries();
            while (en.hasMoreElements()) {
                ZipEntry oldEntry = en.nextElement();
                String name = oldEntry.getName();
                if (name.matches("^META-INF/(.+\\.(SF|RSA|DSA|EC)|MANIFEST\\.MF)$")) {
                    continue;
                }
                if (replacements.containsKey(name)) {
                    writeReplacement(zos, name, replacements.get(name));
                    written.add(name);
                } else {
                    byte[] data = readAllBytes(zf.getInputStream(oldEntry));
                    writeEntry(zos, name, data, oldEntry.getMethod(), oldEntry.getTime());
                }
            }
            for (Map.Entry<String, Replacement> e : replacements.entrySet()) {
                if (!written.contains(e.getKey())) {
                    writeReplacement(zos, e.getKey(), e.getValue());
                }
            }
        }
    }

    private static void writeReplacement(ZipOutputStream zos, String name, Replacement rep) throws IOException {
        byte[] data = Files.readAllBytes(rep.file);
        writeEntry(zos, name, data, rep.method, 0L);
    }

    private static void writeEntry(ZipOutputStream zos, String name, byte[] data, int method, long time) throws IOException {
        ZipEntry ze = new ZipEntry(name);
        ze.setTime(time);
        ze.setMethod(method);
        if (method == ZipEntry.STORED) {
            ze.setSize(data.length);
            ze.setCompressedSize(data.length);
            CRC32 crc = new CRC32();
            crc.update(data);
            ze.setCrc(crc.getValue());
        }
        zos.putNextEntry(ze);
        zos.write(data);
        zos.closeEntry();
    }

    private static byte[] readAllBytes(InputStream is) throws IOException {
        try (InputStream in = is) {
            return in.readAllBytes();
        }
    }
}
