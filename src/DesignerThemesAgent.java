import java.io.FileWriter;
import java.io.PrintWriter;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.Method;

/** -javaagent entry: once the Designer frame is showing with a project loaded, runs designerthemes.Activate() through
 *  the Designer's own ScriptManager on a daemon thread. Never throws; reports to designerThemes.log in the temp folder. */
public final class DesignerThemesAgent {
	private static final String DESIGNER = "com.inductiveautomation.ignition.designer.IgnitionDesigner";
	private static final String CODE = "import designerthemes\ndesignerthemes.Activate()\n";

	public static void premain(String args, Instrumentation inst) {
		try {
			String main = System.getProperty("javaws.sr.main");
			if (main != null && !main.contains("designer")) {
				log("skipped, not the Designer: javaws.sr.main=" + main);
				return;
			}
			long waitMs = 1000L * opt(args, "wait", 900);
			long settleMs = 1000L * opt(args, "settle", 3);
			Thread t = new Thread(() -> run(inst, waitMs, settleMs), "designerthemes-agent");
			t.setDaemon(true);
			t.start();
		} catch (Throwable e) {
			log("agent not started: " + e);
		}
	}

	private static void run(Instrumentation inst, long waitMs, long settleMs) {
		try {
			long deadline = System.currentTimeMillis() + waitMs;
			Object sm = null;
			Class<?> designer = null;
			while (sm == null) {
				if (System.currentTimeMillis() > deadline) {
					log("no Designer frame within " + waitMs / 1000 + " s; theme not activated");
					return;
				}
				Thread.sleep(1000);
				if (designer == null) designer = loaded(inst, DESIGNER);
				if (designer == null) continue;
				Object frame = call(null, designer, "getFrame");
				if (frame == null || !Boolean.TRUE.equals(call(frame, frame.getClass(), "isShowing"))) continue;
				Object ctx = call(frame, frame.getClass(), "getContext");
				if (ctx != null) sm = call(ctx, ctx.getClass(), "getScriptManager");
			}
			Thread.sleep(settleMs);
			ClassLoader cl = designer.getClassLoader();
			Class<?> pyObject = Class.forName("org.python.core.PyObject", false, cl);
			Object locals = call(sm, sm.getClass(), "createLocalsMap");
			Method runCode = sm.getClass().getMethod("runCode", String.class, pyObject, String.class);
			runCode.invoke(sm, CODE, locals, "<designerthemes agent>");
			log("designerthemes.Activate() ran, gateway " + System.getProperty("javaws.sr.gateway.addr.0"));
		} catch (Throwable e) {
			Throwable c = e.getCause() != null ? e.getCause() : e;
			log("designerthemes.Activate() failed: " + String.valueOf(c).replace('\n', ' '));
		}
	}

	/** The already-loaded class of that name, or null; never loads or initialises anything itself. */
	private static Class<?> loaded(Instrumentation inst, String name) {
		for (Class<?> c : inst.getAllLoadedClasses()) {
			if (name.equals(c.getName())) return c;
		}
		return null;
	}

	private static Object call(Object target, Class<?> cls, String name) throws Exception {
		Method m = cls.getMethod(name);
		m.setAccessible(true);
		return m.invoke(target);
	}

	private static long opt(String args, String key, long dflt) {
		if (args == null) return dflt;
		for (String kv : args.split(",")) {
			String[] p = kv.split("=", 2);
			if (p.length == 2 && p[0].trim().equals(key)) {
				try {
					long v = Long.parseLong(p[1].trim());
					return v < 0 ? dflt : v;
				} catch (NumberFormatException e) {
					return dflt;
				}
			}
		}
		return dflt;
	}

	private static void log(String msg) {
		try (PrintWriter w = new PrintWriter(new FileWriter(System.getProperty("java.io.tmpdir")
				+ java.io.File.separator + "designerThemes.log", true))) {
			w.println(new java.util.Date() + " [" + ProcessHandle.current().pid() + "] " + msg);
		} catch (Throwable ignored) {
		}
	}
}
