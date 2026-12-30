import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;

/** Entry point: one JSON request per stdin line, one JSON response per stdout line. */
public final class Main {

    public static void main(String[] args) throws Exception {
        App app = new App();
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), false, StandardCharsets.UTF_8);
        String line;
        while ((line = in.readLine()) != null) {
            String response = app.handleLine(line);
            out.print(response);
            out.print('\n');
            out.flush();
        }
        out.flush();
    }
}
