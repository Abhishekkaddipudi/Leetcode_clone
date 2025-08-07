from flask import Flask, render_template, request, jsonify
import mysql.connector
from mysql.connector import Error
import io
import sys
from contextlib import redirect_stdout, redirect_stderr
import traceback
import threading
import time
import signal
import os

app = Flask(__name__)

# Database configuration
DB_CONFIG = {
    'host': 'localhost',
    'database': 'leetcode_clone',
    'user': 'root',
    'password': '7795'  # Change this to your MySQL password
}

# Global dictionary to track running executions
running_executions = {}

def get_db_connection():
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        return connection
    except Error as e:
        print(f"Error connecting to MySQL: {e}")
        return None

@app.route('/')
def index():
    connection = get_db_connection()
    if not connection:
        return "Database connection failed", 500
    
    cursor = connection.cursor(dictionary=True)
    cursor.execute("SELECT id, title, difficulty FROM problems ORDER BY id")
    problems = cursor.fetchall()
    cursor.close()
    connection.close()
    
    return render_template('index.html', problems=problems)

@app.route('/problem/<int:problem_id>')
def problem(problem_id):
    connection = get_db_connection()
    if not connection:
        return "Database connection failed", 500
    
    cursor = connection.cursor(dictionary=True)
    
    # Get problem details
    cursor.execute("SELECT * FROM problems WHERE id = %s", (problem_id,))
    problem = cursor.fetchone()
    
    if not problem:
        cursor.close()
        connection.close()
        return "Problem not found", 404
    
    # Get test cases
    cursor.execute("SELECT * FROM test_cases WHERE problem_id = %s", (problem_id,))
    test_cases = cursor.fetchall()
    
    cursor.close()
    connection.close()
    
    return render_template('problem.html', problem=problem, test_cases=test_cases)

class TimeoutException(Exception):
    pass

def timeout_handler(execution_id):
    if execution_id in running_executions:
        running_executions[execution_id]['timeout'] = True

@app.route('/submit', methods=['POST'])
def submit():
    data = request.json
    code = data.get('code', '')
    problem_id = data.get('problem_id')
    execution_id = data.get('execution_id', str(time.time()))
    
    if not code or not problem_id:
        return jsonify({'error': 'Missing code or problem_id'}), 400
    
    # Clean and fix indentation
    code = fix_indentation(code)
    
    connection = get_db_connection()
    if not connection:
        return jsonify({'error': 'Database connection failed'}), 500
    
    cursor = connection.cursor(dictionary=True)
    cursor.execute("SELECT * FROM test_cases WHERE problem_id = %s", (problem_id,))
    test_cases = cursor.fetchall()
    cursor.close()
    connection.close()
    
    # Initialize execution tracking
    running_executions[execution_id] = {'timeout': False, 'stopped': False}
    
    results = []
    all_passed = True
    
    for i, test_case in enumerate(test_cases):
        if running_executions.get(execution_id, {}).get('stopped', False):
            break
            
        result = run_test_case(code, test_case['input'], test_case['expected_output'], execution_id)
        results.append(result)
        if not result['passed']:
            all_passed = False
            
        # Check if execution was stopped
        if result.get('stopped', False):
            break
    
    # Clean up execution tracking
    if execution_id in running_executions:
        del running_executions[execution_id]
    
    return jsonify({
        'results': results,
        'all_passed': all_passed,
        'total_tests': len(test_cases),
        'passed_tests': sum(1 for r in results if r['passed'])
    })

@app.route('/stop', methods=['POST'])
def stop_execution():
    data = request.json
    execution_id = data.get('execution_id')
    
    if execution_id and execution_id in running_executions:
        running_executions[execution_id]['stopped'] = True
        return jsonify({'success': True, 'message': 'Execution stopped'})
    
    return jsonify({'success': False, 'message': 'Execution not found'})

def fix_indentation(code):
    """Fix common indentation issues in Python code"""
    lines = code.split('\n')
    fixed_lines = []
    
    for line in lines:
        # Convert tabs to 4 spaces
        line = line.expandtabs(4)
        fixed_lines.append(line)
    
    # Join back and ensure proper indentation
    fixed_code = '\n'.join(fixed_lines)
    
    # Try to parse and reformat the code for better indentation
    try:
        import ast
        import textwrap
        
        # Remove common leading whitespace
        fixed_code = textwrap.dedent(fixed_code)
        
        # Parse to check if it's valid Python
        ast.parse(fixed_code)
        
        return fixed_code
    except:
        # If parsing fails, return original with tab conversion
        return '\n'.join(fixed_lines)

def run_test_case(code, test_input, expected_output, execution_id, timeout_seconds=5):
    try:
        # Check if execution was stopped before starting
        if running_executions.get(execution_id, {}).get('stopped', False):
            return {
                'input': test_input,
                'expected_output': expected_output,
                'user_output': '',
                'passed': False,
                'error': 'Execution stopped by user',
                'stopped': True
            }
        
        # Prepare the execution environment
        local_vars = {}
        
        # Capture stdout and stderr
        stdout_capture = io.StringIO()
        stderr_capture = io.StringIO()
        
        # Prepare input for the code
        input_lines = test_input.strip().split('\n')
        input_iter = iter(input_lines)
        
        def mock_input(prompt=''):
            try:
                return next(input_iter)
            except StopIteration:
                return ''
        
        # Replace built-in input function
        local_vars['input'] = mock_input
        
        # Set up timeout timer
        timer = threading.Timer(timeout_seconds, timeout_handler, [execution_id])
        timer.start()
        
        start_time = time.time()
        
        try:
            with redirect_stdout(stdout_capture), redirect_stderr(stderr_capture):
                # Execute code with periodic checks for stop signal
                exec_globals = local_vars.copy()
                exec_globals['__builtins__'] = __builtins__
                
                # Add a check function that can be called periodically
                def check_execution():
                    if running_executions.get(execution_id, {}).get('stopped', False):
                        raise TimeoutException("Execution stopped by user")
                    if running_executions.get(execution_id, {}).get('timeout', False):
                        raise TimeoutException("Execution timeout")
                    if time.time() - start_time > timeout_seconds:
                        raise TimeoutException("Execution timeout")
                
                exec_globals['_check_execution'] = check_execution
                
                # Modify code to include periodic checks (simple approach)
                # This won't catch all infinite loops but helps with some cases
                modified_code = add_execution_checks(code)
                
                exec(modified_code, exec_globals)
                
        finally:
            timer.cancel()
        
        user_output = stdout_capture.getvalue().strip()
        stderr_output = stderr_capture.getvalue().strip()
        expected_output = expected_output.strip()
        
        # Check if execution was stopped
        if running_executions.get(execution_id, {}).get('stopped', False):
            return {
                'input': test_input,
                'expected_output': expected_output,
                'user_output': user_output,
                'passed': False,
                'error': 'Execution stopped by user',
                'stopped': True
            }
        
        passed = user_output == expected_output
        error_message = stderr_output if stderr_output else None
        
        return {
            'input': test_input,
            'expected_output': expected_output,
            'user_output': user_output,
            'passed': passed,
            'error': error_message
        }
        
    except TimeoutException as e:
        return {
            'input': test_input,
            'expected_output': expected_output,
            'user_output': '',
            'passed': False,
            'error': str(e),
            'stopped': True
        }
    except Exception as e:
        return {
            'input': test_input,
            'expected_output': expected_output,
            'user_output': '',
            'passed': False,
            'error': str(e)
        }

def add_execution_checks(code):
    """Add execution checks to code to help detect infinite loops"""
    lines = code.split('\n')
    modified_lines = []
    
    for line in lines:
        stripped_line = line.strip()
        
        # Add checks before while and for loops
        if stripped_line.startswith('while ') or stripped_line.startswith('for '):
            indent = len(line) - len(line.lstrip())
            check_line = ' ' * (indent + 4) + '_check_execution()'
            modified_lines.append(line)
            modified_lines.append(check_line)
        else:
            modified_lines.append(line)
    
    return '\n'.join(modified_lines)

if __name__ == '__main__':
    app.run(debug=True)
